/***************************************************************************
 *
 * onb_patch: optional in-RAM edit of the Original NOR Boot (ONB) body,
 * applied by the dualboot installer between im3_read() and im3_write().
 *
 * Copyright (C) 2026 Ilya Kargapolov
 *
 * This program is free software; you can redistribute it and/or
 * modify it under the terms of the GNU General Public License
 * as published by the Free Software Foundation; either version 2
 * of the License, or (at your option) any later version.
 *
 * This software is distributed on an "AS IS" basis, WITHOUT WARRANTY OF ANY
 * KIND, either express or implied.
 *
 ****************************************************************************/
#ifndef __ONB_PATCH_H__
#define __ONB_PATCH_H__

#include <stdint.h>

#ifdef IPOD_6G
/* Patch a freshly decrypted ONB body (as produced by im3_read()) in place.
 * Returns non-zero on success. Returns 0 if anything is unexpected
 * (unknown firmware, unexpected layout, ...); `body` is then untouched.
 * The implementation (onb_patch.c) is supplied by the build overlay. */
int onb_patch_body(void *body, uint32_t body_len);
#else
static inline int onb_patch_body(void *body, uint32_t body_len)
{
    (void)body; (void)body_len;
    return 0;
}
#endif

#endif /* __ONB_PATCH_H__ */
