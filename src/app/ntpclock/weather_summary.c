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
#include "weather_summary.h"

#include "ui_util.h"
#include "weather_icon.h"

void weather_summary_create(weather_summary_t *summary, lv_obj_t *parent) {
  summary->row = ui_flex_box(parent, LV_FLEX_FLOW_ROW, 24);
  summary->icon = weather_icon_create(summary->row, WEATHER_ICON_LARGE);

  lv_obj_t *text = ui_flex_box(summary->row, LV_FLEX_FLOW_COLUMN, 6);
  summary->conditions = ui_label(text, &lv_font_montserrat_28, UI_COLOR_TEXT);
  lv_obj_t *temperatures = ui_flex_box(text, LV_FLEX_FLOW_ROW, 18);
  summary->temperature = ui_label(temperatures, &lv_font_montserrat_28, UI_COLOR_TEXT);
  summary->high = ui_label(temperatures, &lv_font_montserrat_28, UI_COLOR_HIGH);
  summary->low = ui_label(temperatures, &lv_font_montserrat_28, UI_COLOR_LOW);
}

void weather_summary_set(weather_summary_t *summary, const weather_t *weather,
                         const char *conditions) {
  weather_icon_set(summary->icon, weather->condition, weather->is_day);
  ui_set_label(summary->conditions, conditions);
  ui_set_labelf(summary->temperature, "%d°", weather->temperature);
  ui_set_labelf(summary->high, "H %d°", weather->high);
  ui_set_labelf(summary->low, "L %d°", weather->low);
}
