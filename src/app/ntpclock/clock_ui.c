/*
 * Copyright (C) 2009 Jon Howell (jonh@jonh.net) and Jeremy Elson
 * (jelson@gmail.com).
 *
 * This program is free software: you can redistribute it and/or modify
 * it under the terms of the GNU General Public License as published by
 * the Free Software Foundation, either version 3 of the License, or
 * (at your option) any later version.
 *
 * This program is distributed in the hope that it will be useful,
 * but WITHOUT ANY WARRANTY; without even the implied warranty of
 * MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
 * GNU General Public License for more details.
 *
 * You should have received a copy of the GNU General Public License
 * along with this program.  If not, see <https://www.gnu.org/licenses/>.
 */
#include "clock_ui.h"

#include <stdio.h>
#include <string.h>

#include "cat_shows.h"
#include "forecast_ui.h"
#include "lvgl.h"
#include "ui_util.h"
#include "weather_summary.h"

#define TIME_Y               (-95)
#define DATE_Y               25
#define WEATHER_Y            135
#define STATUS_BOTTOM_MARGIN 12

// Each character of the time gets a cell of fixed width, so the display
// doesn't shift as digits of different widths come and go.
#define TIME_PLACEHOLDER "--:--:--"
#define TIME_CELLS       (sizeof(TIME_PLACEHOLDER) - 1)
#define DIGIT_CELL_WIDTH 96
#define COLON_CELL_WIDTH 42

// the time's font, rendered by the build at its size
LV_FONT_DECLARE(montserrat_144);

// two taps this close together ask for a show
#define DOUBLE_TAP_MS 400

static lv_obj_t *time_cells[TIME_CELLS];
static lv_obj_t *date_label;
static weather_summary_t weather_summary;
static lv_obj_t *status_label;

// the cat, and which quarter hour she last performed in
static sprite_player_t cat;
static int last_quarter = -1;
static unsigned last_show;
static uint32_t last_tap_ms;

static const char *const WEEKDAYS[] = {"Sunday",   "Monday", "Tuesday", "Wednesday",
                                       "Thursday", "Friday", "Saturday"};
static const char *const MONTHS[] = {"January",   "February", "March",    "April",
                                     "May",       "June",     "July",     "August",
                                     "September", "October",  "November", "December"};

// Style-based alignment, so an object stays put as its content changes
// size.
static void place(lv_obj_t *obj, lv_align_t align, int32_t y) {
  lv_obj_set_align(obj, align);
  lv_obj_set_y(obj, y);
}

static void create_time(lv_obj_t *screen) {
  lv_obj_t *row = ui_flex_box(screen, LV_FLEX_FLOW_ROW, 0);
  place(row, LV_ALIGN_CENTER, TIME_Y);

  for (size_t i = 0; i < TIME_CELLS; i++) {
    lv_obj_t *cell = ui_label(row, &montserrat_144, UI_COLOR_TEXT);
    const bool colon = TIME_PLACEHOLDER[i] == ':';
    lv_obj_set_width(cell, colon ? COLON_CELL_WIDTH : DIGIT_CELL_WIDTH);
    lv_obj_set_style_text_align(cell, LV_TEXT_ALIGN_CENTER, 0);
    time_cells[i] = cell;
  }
}

static void on_weather_tap(lv_event_t *e) {
  forecast_ui_open();
}

// The weather, which a tap opens out into the forecast.
static void create_weather(lv_obj_t *screen) {
  weather_summary_create(&weather_summary, screen);
  place(weather_summary.row, LV_ALIGN_CENTER, WEATHER_Y);
  lv_obj_add_flag(weather_summary.row, LV_OBJ_FLAG_CLICKABLE);
  lv_obj_add_event_cb(weather_summary.row, on_weather_tap, LV_EVENT_SHORT_CLICKED, NULL);
  forecast_ui_create();
}

// The cat performs on the clock's screen, so the forecast gives way to her.
static void play_show(unsigned index) {
  forecast_ui_close();
  last_show = index;
  sprite_player_play(&cat, &cat_shows[index]);
}

// Any show but the last one.
static void play_random_show(void) {
  unsigned index = lv_rand(0, cat_show_count - 1);
  if (index == last_show) {
    index = (index + 1) % cat_show_count;
  }
  play_show(index);
}

static void on_tap(lv_event_t *e) {
  const uint32_t now = lv_tick_get();
  const bool double_tap = now - last_tap_ms < DOUBLE_TAP_MS;
  last_tap_ms = now;
  if (double_tap && !sprite_player_is_playing(&cat)) {
    play_random_show();
  }
}

void clock_ui_create(const sprite_blob_t *cat_frames) {
  lv_obj_t *screen = lv_screen_active();
  lv_obj_set_style_bg_color(screen, lv_color_black(), 0);
  // the cat walks in from beyond the edges; the screen must not scroll
  // after her
  lv_obj_clear_flag(screen, LV_OBJ_FLAG_SCROLLABLE);
  // a double tap anywhere but on the weather starts a show
  lv_obj_add_event_cb(screen, on_tap, LV_EVENT_SHORT_CLICKED, NULL);

  create_time(screen);
  date_label = ui_label(screen, &lv_font_montserrat_28, UI_COLOR_HEADING);
  place(date_label, LV_ALIGN_CENTER, DATE_Y);
  create_weather(screen);
  status_label = ui_label(screen, &lv_font_montserrat_20, UI_COLOR_FAINT);
  place(status_label, LV_ALIGN_BOTTOM_MID, -STATUS_BOTTOM_MARGIN);

  // the cat is created last so she walks in front of everything
  sprite_player_init(&cat, screen, cat_frames, cat_shows, cat_show_count);
  lv_obj_clear_flag(cat.image, LV_OBJ_FLAG_CLICKABLE);

  clock_ui_set_time(NULL);
  clock_ui_set_weather(NULL);
  clock_ui_set_status("");
}

// A show at the top of each quarter hour.
static void quarter_hour_show(const struct tm *t) {
  const int quarter = (t->tm_yday * 24 + t->tm_hour) * 4 + t->tm_min / 15;
  if (t->tm_min % 15 != 0 || quarter == last_quarter) {
    return;
  }
  last_quarter = quarter;
  play_random_show();
}

bool clock_ui_play_show(const char *name) {
  for (unsigned i = 0; i < cat_show_count; i++) {
    if (strcmp(cat_shows[i].name, name) == 0) {
      play_show(i);
      return true;
    }
  }
  return false;
}

static void set_time_text(const char *text) {
  for (size_t i = 0; i < TIME_CELLS; i++) {
    const char cell_text[2] = {text[i], '\0'};
    ui_set_label(time_cells[i], cell_text);
  }
}

void clock_ui_set_time(const struct tm *t) {
  if (t == NULL) {
    set_time_text(TIME_PLACEHOLDER);
    ui_set_label(date_label, "");
    return;
  }
  char text[32];
  snprintf(text, sizeof(text), "%02d:%02d:%02d", t->tm_hour, t->tm_min, t->tm_sec);
  set_time_text(text);
  ui_set_labelf(date_label, "%s, %s %d", WEEKDAYS[t->tm_wday], MONTHS[t->tm_mon], t->tm_mday);
  quarter_hour_show(t);
}

void clock_ui_set_weather(const weather_t *weather) {
  forecast_ui_set_weather(weather);
  if (weather == NULL) {
    lv_obj_add_flag(weather_summary.row, LV_OBJ_FLAG_HIDDEN);
    return;
  }
  lv_obj_clear_flag(weather_summary.row, LV_OBJ_FLAG_HIDDEN);
  weather_summary_set(&weather_summary, weather, weather_condition_name(weather->condition));
}

void clock_ui_show_forecast(void) {
  forecast_ui_open();
}

void clock_ui_set_status(const char *status) {
  ui_set_label(status_label, status);
}
