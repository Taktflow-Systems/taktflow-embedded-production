/* SPDX-License-Identifier: Apache-2.0 */
/* Linked into a program built with -fsanitize-coverage=trace-pc; without the shim the program runs as ever. */
#include <stdint.h>

extern __attribute__((weak)) void xil_edge(uintptr_t pc);

void __sanitizer_cov_trace_pc(void);
void __sanitizer_cov_trace_pc(void)
{
    if (xil_edge) xil_edge((uintptr_t)__builtin_return_address(0));
}
