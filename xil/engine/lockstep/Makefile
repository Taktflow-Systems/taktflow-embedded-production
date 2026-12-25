# SPDX-License-Identifier: Apache-2.0
# all: the preload library and the kernel into OUT. ecus: the seven ECU programs into build/xil/<ecu>/.

HERE := $(dir $(abspath $(lastword $(MAKEFILE_LIST))))
ROOT := $(abspath $(HERE)/../../..)
OUT ?= $(ROOT)/build/xil/lockstep
CC ?= gcc
CFLAGS = -std=gnu11 -O2 -g -Wall -Wextra -Werror -fPIC -shared
ECUS = cvc fzc rzc sc bcm icu tcu

.PHONY: all ecus

all: $(OUT)/shim.so $(OUT)/kernel.so

$(OUT)/shim.so: $(HERE)shim.c $(HERE)refuse.c $(HERE)protocol.h
	@mkdir -p $(OUT)
	$(CC) $(CFLAGS) -fno-builtin -U_FORTIFY_SOURCE -o $@ $(HERE)shim.c $(HERE)refuse.c -ldl

$(OUT)/kernel.so: $(HERE)kernel.c $(HERE)protocol.h
	@mkdir -p $(OUT)
	$(CC) $(CFLAGS) -o $@ $(HERE)kernel.c

ecus:
	for e in $(ECUS); do \
		$(MAKE) -C $(ROOT) -f firmware/platform/posix/Makefile.posix TARGET=$$e TIMING=target BUILD=build/xil/$$e || exit 1; \
	done
