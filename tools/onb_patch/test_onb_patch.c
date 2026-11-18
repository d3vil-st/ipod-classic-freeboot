/*
 * Host test of the on-device patcher: run onb_patch_body() on a stock ONB
 * and emit the resulting 773641a1 region for comparison.
 *
 * Copyright (C) 2026 Ilya Kargapolov
 *
 * This program is free software; you can redistribute it and/or modify
 * it under the terms of the GNU General Public License as published by
 * the Free Software Foundation; either version 2 of the License, or
 * (at your option) any later version.
 *
 * This program is distributed in the hope that it will be useful,
 * but WITHOUT ANY WARRANTY; without even the implied warranty of
 * MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
 * GNU General Public License for more details.
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>
#include "onb_patch.h"
#include "onb_patch_data.h"
static uint32_t rd24(const uint8_t*p){return p[0]|(p[1]<<8)|(p[2]<<16);}
int main(int argc,char**argv){
    if(argc<3){fprintf(stderr,"usage: %s <onb.dec> <region_out.bin>\n",argv[0]);return 2;}
    FILE*f=fopen(argv[1],"rb"); if(!f){perror(argv[1]);return 2;}
    fseek(f,0,SEEK_END); long n=ftell(f); fseek(f,0,SEEK_SET);
    uint8_t*buf=malloc(n); if(fread(buf,1,n,f)!=(size_t)n){perror("read");return 2;} fclose(f);
    /* strip IMG1 0x800 header -> body */
    uint8_t*body = (memcmp(buf,"8702",4)==0)? buf+0x800 : buf;
    uint32_t body_len = (uint32_t)(n - (body-buf));
    int rc = onb_patch_body(body, body_len);
    printf("onb_patch_body -> %d\n", rc);
    if(rc!=1) return 1;
    /* locate 773641a1 region in the patched body */
    uint8_t*p=body; long lim=body_len-16; long off=-1;
    for(long i=0;i<=lim;i++){ if(memcmp(body+i,guid_773641a1,16)==0){off=i;break;} }
    if(off<0){fprintf(stderr,"guid not found post-patch\n");return 1;}
    uint32_t size=rd24(body+off+20); uint32_t aligned=(size+7)&~7u;
    FILE*o=fopen(argv[2],"wb"); fwrite(body+off,1,aligned,o); fclose(o);
    printf("wrote region off=0x%lx size=%u aligned=%u\n",off,size,aligned);
    return 0;
}
