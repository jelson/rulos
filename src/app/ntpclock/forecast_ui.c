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
#include "forecast_ui.h"

#include <time.h>

#include "lvgl.h"
#include "ui_util.h"
#include "weather_icon.h"
#include "weather_summary.h"

// how long the forecast stays up when nobody taps it away
#define CLOSE_AFTER_MS 30000

// The hours ahead are shown in columns of a few hours each.
#define HOURS_PER_COLUMN 3
#define HOUR_COLUMNS     (WEATHER_HOURS / HOURS_PER_COLUMN)

// the sections stop short of the screen's sides
#define SECTIONS_WIDTH lv_pct(94)
#define SECTION_GAP    12

// An hour's bar is this tall at a 100% chance of precipitation. Every bar
// is at least the minimum, which marks the place of an hour with no chance.
#define BAR_MAX_HEIGHT 56
#define BAR_MIN_HEIGHT 2
#define BAR_GAP        3
#define BAR_SIDE_PAD   5
// between the bars and the number over them
#define BAR_HEADROOM 4

// A column of hours: when it starts, the weather then, and the chance of
// precipitation in it, as a number for the whole column over a bar for
// each of its hours.
typedef struct {
  lv_obj_t *start;
  lv_obj_t *icon;
  lv_obj_t *temperature;
  lv_obj_t *precipitation_chance;
  lv_obj_t *bars[HOURS_PER_COLUMN];
} hour_column_t;

static lv_obj_t *screen;
// the screen the forecast took the display from; NULL while it is closed
static lv_obj_t *covered_screen;
static lv_timer_t *close_timer;
static bool has_weather;

static weather_summary_t summary;
static lv_obj_t *feels_like_label;
static lv_obj_t *humidity_label;
static lv_obj_t *wind_label;
static lv_obj_t *sunrise_label;
static lv_obj_t *sunset_label;
static hour_column_t hour_columns[HOUR_COLUMNS];

// A row as wide as its parent.
static lv_obj_t *full_row(lv_obj_t *parent) {
  lv_obj_t *row = ui_flex_box(parent, LV_FLEX_FLOW_ROW, 0);
  lv_obj_set_width(row, lv_pct(100));
  return row;
}

// A column taking an equal share of its row's width.
static lv_obj_t *equal_column(lv_obj_t *row, int32_t gap) {
  lv_obj_t *column = ui_flex_box(row, LV_FLEX_FLOW_COLUMN, gap);
  lv_obj_set_flex_grow(column, 1);
  return column;
}

static lv_obj_t *filled_box(lv_obj_t *parent, lv_color_t color) {
  lv_obj_t *box = lv_obj_create(parent);
  lv_obj_remove_style_all(box);
  lv_obj_clear_flag(box, LV_OBJ_FLAG_CLICKABLE);
  lv_obj_set_style_bg_color(box, color, 0);
  lv_obj_set_style_bg_opa(box, LV_OPA_COVER, 0);
  return box;
}

// A line between sections.
static void create_rule(lv_obj_t *parent) {
  lv_obj_set_size(filled_box(parent, UI_COLOR_FAINT), lv_pct(100), 1);
}

// One of the details: a caption over its value. Returns the value's label.
static lv_obj_t *create_detail(lv_obj_t *row, const char *caption) {
  lv_obj_t *column = equal_column(row, 2);
  lv_label_set_text(ui_label(column, &lv_font_montserrat_20, UI_COLOR_HEADING), caption);
  return ui_label(column, &lv_font_montserrat_28, UI_COLOR_TEXT);
}

static void create_hour_column(hour_column_t *column, lv_obj_t *row) {
  lv_obj_t *box = equal_column(row, 2);
  column->start = ui_label(box, &lv_font_montserrat_20, UI_COLOR_HEADING);
  column->icon = weather_icon_create(box, WEATHER_ICON_SMALL);
  column->temperature = ui_label(box, &lv_font_montserrat_28, UI_COLOR_TEXT);
  column->precipitation_chance = ui_label(box, &lv_font_montserrat_20, UI_COLOR_LOW);

  // the bars stand side by side on the bottom of their box
  lv_obj_t *bars = ui_flex_box(box, LV_FLEX_FLOW_ROW, BAR_GAP);
  lv_obj_set_size(bars, lv_pct(100), BAR_MAX_HEIGHT);
  lv_obj_set_style_pad_hor(bars, BAR_SIDE_PAD, 0);
  lv_obj_set_style_margin_top(bars, BAR_HEADROOM, 0);
  lv_obj_set_flex_align(bars, LV_FLEX_ALIGN_START, LV_FLEX_ALIGN_END, LV_FLEX_ALIGN_END);
  for (int h = 0; h < HOURS_PER_COLUMN; h++) {
    column->bars[h] = filled_box(bars, UI_COLOR_LOW);
    lv_obj_set_flex_grow(column->bars[h], 1);
  }
}

static void on_tap(lv_event_t *e) {
  forecast_ui_close();
}

static void on_timeout(lv_timer_t *timer) {
  forecast_ui_close();
}

void forecast_ui_create(void) {
  screen = lv_obj_create(NULL);
  lv_obj_set_style_bg_color(screen, lv_color_black(), 0);
  lv_obj_clear_flag(screen, LV_OBJ_FLAG_SCROLLABLE);
  // a tap anywhere closes it
  lv_obj_add_event_cb(screen, on_tap, LV_EVENT_SHORT_CLICKED, NULL);

  lv_obj_t *sections = ui_flex_box(screen, LV_FLEX_FLOW_COLUMN, SECTION_GAP);
  lv_obj_set_width(sections, SECTIONS_WIDTH);
  lv_obj_center(sections);

  weather_summary_create(&summary, sections);

  create_rule(sections);
  lv_obj_t *details = full_row(sections);
  feels_like_label = create_detail(details, "Feels like");
  humidity_label = create_detail(details, "Humidity");
  wind_label = create_detail(details, "Wind");
  sunrise_label = create_detail(details, "Sunrise");
  sunset_label = create_detail(details, "Sunset");

  create_rule(sections);
  lv_obj_t *hours = full_row(sections);
  for (int c = 0; c < HOUR_COLUMNS; c++) {
    create_hour_column(&hour_columns[c], hours);
  }

  close_timer = lv_timer_create(on_timeout, CLOSE_AFTER_MS, NULL);
  lv_timer_pause(close_timer);
}

static void set_time_of_day(lv_obj_t *label, time_t time) {
  struct tm local;
  localtime_r(&time, &local);
  ui_set_labelf(label, "%02d:%02d", local.tm_hour, local.tm_min);
}

// A column shows the weather at its start, except for what a look at one
// moment would miss: its icon is for the worst conditions of its hours,
// and its chance of precipitation the highest of theirs.
static void set_hour_column(hour_column_t *column, const weather_hour_t *hours) {
  weather_condition_t worst = hours[0].condition;
  int highest_chance = 0;
  for (int h = 0; h < HOURS_PER_COLUMN; h++) {
    const int chance = hours[h].precipitation_chance;
    worst = LV_MAX(worst, hours[h].condition);
    highest_chance = LV_MAX(highest_chance, chance);
    lv_obj_set_height(column->bars[h], LV_MAX(BAR_MIN_HEIGHT, chance * BAR_MAX_HEIGHT / 100));
  }
  set_time_of_day(column->start, hours[0].start);
  weather_icon_set(column->icon, worst, hours[0].is_day);
  ui_set_labelf(column->temperature, "%d°", hours[0].temperature);
  ui_set_labelf(column->precipitation_chance, "%d%%", highest_chance);
}

void forecast_ui_set_weather(const weather_t *weather) {
  has_weather = weather != NULL;
  if (!has_weather) {
    forecast_ui_close();
    return;
  }

  weather_summary_set(&summary, weather, weather->description);
  ui_set_labelf(feels_like_label, "%d°", weather->feels_like);
  ui_set_labelf(humidity_label, "%d%%", weather->humidity);
  ui_set_labelf(wind_label, "%d %s", weather->wind_speed, weather->wind_speed_unit);
  set_time_of_day(sunrise_label, weather->sunrise);
  set_time_of_day(sunset_label, weather->sunset);
  for (int c = 0; c < HOUR_COLUMNS; c++) {
    set_hour_column(&hour_columns[c], &weather->hours[c * HOURS_PER_COLUMN]);
  }
}

void forecast_ui_open(void) {
  if (!has_weather || covered_screen != NULL) {
    return;
  }
  covered_screen = lv_screen_active();
  lv_screen_load(screen);
  lv_timer_reset(close_timer);
  lv_timer_resume(close_timer);
}

void forecast_ui_close(void) {
  if (covered_screen == NULL) {
    return;
  }
  lv_timer_pause(close_timer);
  lv_screen_load(covered_screen);
  covered_screen = NULL;
}
