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

#include <stdbool.h>
#include <time.h>

// A weather report in the terms a display cares about, independent of the
// service it came from.

// In order of increasing severity: of two conditions, the worse is the
// greater.
typedef enum {
  WEATHER_CLEAR,
  WEATHER_PARTLY_CLOUDY,
  WEATHER_CLOUDY,
  WEATHER_FOG,
  WEATHER_RAIN,
  WEATHER_SNOW,
  WEATHER_THUNDERSTORM,
  WEATHER_CONDITION_COUNT,
} weather_condition_t;

// how many hours ahead a report looks
#define WEATHER_HOURS 24

// One hour of the forecast.
typedef struct {
  time_t start;
  weather_condition_t condition;
  bool is_day;
  int temperature;
  // percent
  int precipitation_chance;
} weather_hour_t;

// Temperatures and the wind speed are in whatever units the report was
// requested in.
typedef struct {
  // Now. The description says more than the condition's name does:
  // "Light drizzle", say, where the condition is rain.
  weather_condition_t condition;
  const char *description;
  bool is_day;
  int temperature;
  int feels_like;
  // percent
  int humidity;
  int wind_speed;
  // e.g. "mph"
  const char *wind_speed_unit;

  // today
  int low;
  int high;
  time_t sunrise;
  time_t sunset;

  // the hours ahead, starting with the one under way
  weather_hour_t hours[WEATHER_HOURS];
} weather_t;

// e.g. "Partly cloudy"
const char *weather_condition_name(weather_condition_t condition);
