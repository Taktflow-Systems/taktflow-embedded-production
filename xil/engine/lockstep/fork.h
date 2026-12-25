/* SPDX-License-Identifier: Apache-2.0 */
/* What the shim needs to make a copy of its program: a second process and private copies of its open files. */
#ifndef XIL_LOCKSTEP_FORK_H
#define XIL_LOCKSTEP_FORK_H

#include <sys/types.h>

/* As fork, but the new process is a child of the caller's parent, the engine, which reaps every program itself. */
pid_t xil_sibling(void);

/* Reopen every file open below from as the same file below to, at the same read position. Returns 0 or -1. */
int xil_move_files(const char *from, const char *to);

#endif
