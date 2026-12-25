/**
 * @file    sc_reset.c
 * @brief   Decision about the cause of the last reset (SSR-SC-006, -007)
 * @date    2026-12-25
 *
 * @safety_req SWR-SC-025
 * @note    Safety level: ASIL D
 * @copyright Taktflow Systems 2026
 */
#include "sc_reset.h"

boolean SC_Reset_IsPowerOn(uint32 sysesr)
{
    /* Other flags may come with PORST (the reset pin is driven at power-on), so only PORST decides */
    return ((sysesr & SC_SYSESR_PORST) != 0u) ? TRUE : FALSE;
}
