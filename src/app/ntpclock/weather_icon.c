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
#include "weather_icon.h"

#include <stdint.h>

// Declares the icons of one size, which the build names <prefix><icon
// file's name>.
#define DECLARE_ICONS(prefix)                    \
  LV_IMAGE_DECLARE(prefix##clear_day);           \
  LV_IMAGE_DECLARE(prefix##clear_night);         \
  LV_IMAGE_DECLARE(prefix##partly_cloudy_day);   \
  LV_IMAGE_DECLARE(prefix##partly_cloudy_night); \
  LV_IMAGE_DECLARE(prefix##cloudy);              \
  LV_IMAGE_DECLARE(prefix##fog);                 \
  LV_IMAGE_DECLARE(prefix##rain);                \
  LV_IMAGE_DECLARE(prefix##snow);                \
  LV_IMAGE_DECLARE(prefix##thunderstorms);

// Those icons by condition, then night (0) or day (1).
#define ICONS_BY_CONDITION(prefix)                                                          \
  {                                                                                         \
      [WEATHER_CLEAR] = {&prefix##clear_night, &prefix##clear_day},                         \
      [WEATHER_PARTLY_CLOUDY] = {&prefix##partly_cloudy_night, &prefix##partly_cloudy_day}, \
      [WEATHER_CLOUDY] = {&prefix##cloudy, &prefix##cloudy},                                \
      [WEATHER_FOG] = {&prefix##fog, &prefix##fog},                                         \
      [WEATHER_RAIN] = {&prefix##rain, &prefix##rain},                                      \
      [WEATHER_SNOW] = {&prefix##snow, &prefix##snow},                                      \
      [WEATHER_THUNDERSTORM] = {&prefix##thunderstorms, &prefix##thunderstorms},            \
  }

DECLARE_ICONS(icon_)
DECLARE_ICONS(icon_small_)

static const lv_image_dsc_t *const ICONS[WEATHER_ICON_SIZE_COUNT][WEATHER_CONDITION_COUNT][2] = {
    [WEATHER_ICON_LARGE] = ICONS_BY_CONDITION(icon_),
    [WEATHER_ICON_SMALL] = ICONS_BY_CONDITION(icon_small_),
};

// An icon carries its size as its user data.
lv_obj_t *weather_icon_create(lv_obj_t *parent, weather_icon_size_t size) {
  lv_obj_t *icon = lv_image_create(parent);
  lv_obj_set_user_data(icon, (void *)(intptr_t)size);
  return icon;
}

void weather_icon_set(lv_obj_t *icon, weather_condition_t condition, bool is_day) {
  const weather_icon_size_t size = (weather_icon_size_t)(intptr_t)lv_obj_get_user_data(icon);
  const lv_image_dsc_t *image = ICONS[size][condition][is_day ? 1 : 0];
  if (lv_image_get_src(icon) != image) {
    lv_image_set_src(icon, image);
  }
}
