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

#include "periph/weather/weather.h"

// The weather in full, on an LVGL screen of its own: the conditions now in
// more detail than the clock's screen has room for, and the day ahead hour
// by hour. Opened, it takes the display from the screen that has it, and
// gives the display back when it is tapped or has been up for a while.

void forecast_ui_create(void);

// Gives it the report to show, or NULL when there is none, which closes it.
void forecast_ui_set_weather(const weather_t *weather);

// Opens it, if it has a report to show.
void forecast_ui_open(void);

void forecast_ui_close(void);
