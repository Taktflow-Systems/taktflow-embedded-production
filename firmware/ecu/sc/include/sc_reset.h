/**
 * @file    sc_reset.h
 * @brief   Decision about the cause of the last reset (SSR-SC-006, -007)
 * @date    2026-12-25
 *
 * @safety_req SWR-SC-025
 * @note    Safety level: ASIL D
 * @copyright Taktflow Systems 2026
 */
#ifndef SC_RESET_H
#define SC_RESET_H

#include "sc_types.h"

#define SC_SYSESR_PORST   0x00008000u   /* TMS570 system exception status: power-on reset */

/**
 * @brief   Decide whether a reset cause allows the relay to close
 * @param   sysesr  System exception status as it was before the startup cleared it
 * @return  TRUE only with the power-on flag; every other and every unknown cause gives FALSE
 * @note    Pure function, no register access.
 */
boolean SC_Reset_IsPowerOn(uint32 sysesr);

#endif /* SC_RESET_H */
