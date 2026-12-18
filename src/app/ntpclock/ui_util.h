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

// What the clock's screens are built from, so they look alike.

#define UI_COLOR_TEXT    lv_color_white()
#define UI_COLOR_HEADING lv_color_hex(0x89B4FA)
#define UI_COLOR_HIGH    lv_color_hex(0xF9A66C)
#define UI_COLOR_LOW     lv_color_hex(0x7DCFFF)
#define UI_COLOR_FAINT   lv_color_hex(0x6C7086)

// A bare container, sized by its children and laying them out in a row or
// column with a gap between them. Taps on it land on what is behind it.
lv_obj_t *ui_flex_box(lv_obj_t *parent, lv_flex_flow_t flow, int32_t gap);

lv_obj_t *ui_label(lv_obj_t *parent, const lv_font_t *font, lv_color_t color);

// Sets a label's text. A label that already says it is left alone: LVGL
// redraws a label whenever its text is set.
void ui_set_label(lv_obj_t *label, const char *text);

// The same, with the text given as printf takes it.
void ui_set_labelf(lv_obj_t *label, const char *format, ...) __attribute__((format(printf, 2, 3)));
