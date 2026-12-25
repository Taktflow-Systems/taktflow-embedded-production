# SPDX-License-Identifier: Apache-2.0
# all: the preload library and the kernel into OUT. ecus: the seven ECU programs into build/xil/<ecu>/.
# ecus-edges: the same programs with code edges into EDGES/<ecu>/.

HERE := $(dir $(abspath $(lastword $(MAKEFILE_LIST))))
ROOT := $(abspath $(HERE)/../../..)
OUT ?= $(ROOT)/build/xil/lockstep
EDGES ?= $(ROOT)/build/xil-edges
CC ?= gcc
CFLAGS = -std=gnu11 -O2 -g -Wall -Wextra -Werror -fPIC -shared
ECUS = cvc fzc rzc sc bcm icu tcu

.PHONY: all ecus ecus-edges

all: $(OUT)/shim.so $(OUT)/kernel.so

$(OUT)/shim.so: $(HERE)shim.c $(HERE)refuse.c $(HERE)fork.c $(HERE)fork.h $(HERE)protocol.h
	@mkdir -p $(OUT)
	$(CC) $(CFLAGS) -fno-builtin -U_FORTIFY_SOURCE -o $@ $(HERE)shim.c $(HERE)refuse.c $(HERE)fork.c -ldl

$(OUT)/kernel.so: $(HERE)kernel.c $(HERE)protocol.h
	@mkdir -p $(OUT)
	$(CC) $(CFLAGS) -o $@ $(HERE)kernel.c

ecus:
	for e in $(ECUS); do \
		$(MAKE) -C $(ROOT) -f firmware/platform/posix/Makefile.posix TARGET=$$e TIMING=target BUILD=build/xil/$$e || exit 1; \
	done

# Not instrumented itself: it only hands each block's address to the shim.
$(EDGES)/edge.o: $(HERE)edge.c
	@mkdir -p $(EDGES)
	$(CC) -std=gnu11 -O2 -g -Wall -Wextra -Werror -c -o $@ $<

ecus-edges: $(EDGES)/edge.o
	for e in $(ECUS); do \
		$(MAKE) -C $(ROOT) -f firmware/platform/posix/Makefile.posix TARGET=$$e TIMING=target BUILD=$(EDGES)/$$e \
			COV_CFLAGS=-fsanitize-coverage=trace-pc COV_LDFLAGS=$(EDGES)/edge.o || exit 1; \
	done
