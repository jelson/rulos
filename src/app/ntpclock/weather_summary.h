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
#pragma once

#include "lvgl.h"
#include "periph/weather/weather.h"

// The weather now in one row: an icon, a line of words for the conditions,
// and under the words the temperature with the day's high and low.
typedef struct {
  lv_obj_t *row;
  lv_obj_t *icon;
  lv_obj_t *conditions;
  lv_obj_t *temperature;
  lv_obj_t *high;
  lv_obj_t *low;
} weather_summary_t;

void weather_summary_create(weather_summary_t *summary, lv_obj_t *parent);

// Shows a report, with `conditions` as the line of words.
void weather_summary_set(weather_summary_t *summary, const weather_t *weather,
                         const char *conditions);
