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
#include "periph/openmeteo/openmeteo.h"

#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

// Times are asked for as Unix timestamps, which read as numbers like every
// other field. The request line is 408 bytes at its longest, inside the 512
// that the ESP32's HTTP client has room to send one in.
void openmeteo_url(char *buf, size_t buflen, float latitude, float longitude, bool fahrenheit) {
  snprintf(buf, buflen,
           "http://api.open-meteo.com/v1/forecast?latitude=%.4f&longitude=%.4f"
           "&current=temperature_2m,apparent_temperature,relative_humidity_2m,weather_code,is_day,"
           "wind_speed_10m"
           "&hourly=temperature_2m,weather_code,precipitation_probability,is_day&forecast_hours=%d"
           "&daily=temperature_2m_max,temperature_2m_min,sunrise,sunset&forecast_days=1"
           "&temperature_unit=%s&wind_speed_unit=%s&timezone=auto&timeformat=unixtime",
           latitude, longitude, WEATHER_HOURS, fahrenheit ? "fahrenheit" : "celsius",
           fahrenheit ? "mph" : "kmh");
}

// Finds "key": in the reply at or after `from` and reads the `count`
// numbers after it: a lone value, or the leading elements of an array. The
// reply is small and its shape fixed, so this does instead of a JSON
// parser. The reply also has a units block naming each key with a string
// value, which is why lookups are anchored to a section.
static bool find_numbers(const char *from, const char *key, double *values, int count) {
  char quoted[64];
  snprintf(quoted, sizeof(quoted), "\"%s\":", key);
  const char *p = strstr(from, quoted);
  if (p == NULL) {
    return false;
  }
  p += strlen(quoted);
  if (*p == '[') {
    p++;
  }
  for (int i = 0; i < count; i++) {
    char *end;
    values[i] = strtod(p, &end);
    if (end == p) {
      return false;
    }
    p = end;
    if (*p == ',') {
      p++;
    }
  }
  return true;
}

// The service reports conditions as WMO weather interpretation codes.
typedef struct {
  int code;
  weather_condition_t condition;
  const char *description;
} wmo_code_t;

static const wmo_code_t WMO_CODES[] = {
    {0, WEATHER_CLEAR, "Clear"},
    {1, WEATHER_PARTLY_CLOUDY, "Mostly clear"},
    {2, WEATHER_PARTLY_CLOUDY, "Partly cloudy"},
    {3, WEATHER_CLOUDY, "Overcast"},
    {45, WEATHER_FOG, "Fog"},
    {48, WEATHER_FOG, "Freezing fog"},
    {51, WEATHER_RAIN, "Light drizzle"},
    {53, WEATHER_RAIN, "Drizzle"},
    {55, WEATHER_RAIN, "Heavy drizzle"},
    {56, WEATHER_RAIN, "Light freezing drizzle"},
    {57, WEATHER_RAIN, "Freezing drizzle"},
    {61, WEATHER_RAIN, "Light rain"},
    {63, WEATHER_RAIN, "Rain"},
    {65, WEATHER_RAIN, "Heavy rain"},
    {66, WEATHER_RAIN, "Light freezing rain"},
    {67, WEATHER_RAIN, "Freezing rain"},
    {71, WEATHER_SNOW, "Light snow"},
    {73, WEATHER_SNOW, "Snow"},
    {75, WEATHER_SNOW, "Heavy snow"},
    {77, WEATHER_SNOW, "Snow grains"},
    {80, WEATHER_RAIN, "Light showers"},
    {81, WEATHER_RAIN, "Showers"},
    {82, WEATHER_RAIN, "Heavy showers"},
    {85, WEATHER_SNOW, "Light snow showers"},
    {86, WEATHER_SNOW, "Heavy snow showers"},
    {95, WEATHER_THUNDERSTORM, "Thunderstorm"},
    {96, WEATHER_THUNDERSTORM, "Thunderstorm, hail"},
    {99, WEATHER_THUNDERSTORM, "Thunderstorm, heavy hail"},
};

// what a code missing from the table is taken for
static const wmo_code_t UNKNOWN_WMO_CODE = {-1, WEATHER_CLOUDY, "Cloudy"};

static const wmo_code_t *wmo_code(double code) {
  for (size_t i = 0; i < sizeof(WMO_CODES) / sizeof(WMO_CODES[0]); i++) {
    if (WMO_CODES[i].code == (int)code) {
      return &WMO_CODES[i];
    }
  }
  return &UNKNOWN_WMO_CODE;
}

static int rounded(double value) {
  return (int)lround(value);
}

bool openmeteo_parse(const char *json, weather_t *weather) {
  const char *current = strstr(json, "\"current\":");
  const char *hourly = strstr(json, "\"hourly\":");
  const char *daily = strstr(json, "\"daily\":");
  if (current == NULL || hourly == NULL || daily == NULL) {
    return false;
  }

  double temperature, feels_like, humidity, code, is_day, wind_speed;
  if (!find_numbers(current, "temperature_2m", &temperature, 1) ||
      !find_numbers(current, "apparent_temperature", &feels_like, 1) ||
      !find_numbers(current, "relative_humidity_2m", &humidity, 1) ||
      !find_numbers(current, "weather_code", &code, 1) ||
      !find_numbers(current, "is_day", &is_day, 1) ||
      !find_numbers(current, "wind_speed_10m", &wind_speed, 1)) {
    return false;
  }
  const wmo_code_t *now = wmo_code(code);
  weather->condition = now->condition;
  weather->description = now->description;
  weather->is_day = is_day != 0;
  weather->temperature = rounded(temperature);
  weather->feels_like = rounded(feels_like);
  weather->humidity = rounded(humidity);
  weather->wind_speed = rounded(wind_speed);
  // the units block says which unit the wind speed came in
  weather->wind_speed_unit = strstr(json, "\"wind_speed_10m\":\"mp/h\"") != NULL ? "mph" : "km/h";

  double high, low, sunrise, sunset;
  if (!find_numbers(daily, "temperature_2m_max", &high, 1) ||
      !find_numbers(daily, "temperature_2m_min", &low, 1) ||
      !find_numbers(daily, "sunrise", &sunrise, 1) || !find_numbers(daily, "sunset", &sunset, 1)) {
    return false;
  }
  weather->high = rounded(high);
  weather->low = rounded(low);
  weather->sunrise = (time_t)sunrise;
  weather->sunset = (time_t)sunset;

  double starts[WEATHER_HOURS], temperatures[WEATHER_HOURS], codes[WEATHER_HOURS];
  double precipitation_chances[WEATHER_HOURS], are_day[WEATHER_HOURS];
  if (!find_numbers(hourly, "time", starts, WEATHER_HOURS) ||
      !find_numbers(hourly, "temperature_2m", temperatures, WEATHER_HOURS) ||
      !find_numbers(hourly, "weather_code", codes, WEATHER_HOURS) ||
      !find_numbers(hourly, "precipitation_probability", precipitation_chances, WEATHER_HOURS) ||
      !find_numbers(hourly, "is_day", are_day, WEATHER_HOURS)) {
    return false;
  }
  for (int i = 0; i < WEATHER_HOURS; i++) {
    weather_hour_t *hour = &weather->hours[i];
    hour->start = (time_t)starts[i];
    hour->condition = wmo_code(codes[i])->condition;
    hour->is_day = are_day[i] != 0;
    hour->temperature = rounded(temperatures[i]);
    hour->precipitation_chance = rounded(precipitation_chances[i]);
  }
  return true;
}
