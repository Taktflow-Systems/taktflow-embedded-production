/**
 * @file    Main_Tick.h
 * @brief   Period bookkeeping of the ECU main loops
 * @author  Taktflow Systems
 * @date    2026-12-25
 */
#ifndef MAIN_TICK_H
#define MAIN_TICK_H

#include "Std_Types.h"

/* A late loop catches up this many periods at most, then starts again from now */
#define MAIN_TICK_MAX_BACKLOG  10u

/**
 * @brief  New "last run" time of a periodic block that is due
 * @param  last    previous value, 0 before the first run
 * @param  now     current time, same unit as last, free to wrap
 * @param  period  block period
 * @return last + period so that late wake-ups do not lengthen the period, or now
 * @note   Reentrant, no state.
 */
static inline uint32 Main_TickAdvance(uint32 last, uint32 now, uint32 period)
{
    if ((last == 0u) || ((now - last) >= (MAIN_TICK_MAX_BACKLOG * period))) {
        return now;
    }
    return last + period;
}

/**
 * @brief  New "last run" time of a block that runs watchdog supervision cycles
 * @return last + period, or now when a whole period was lost: a replayed cycle has no checkpoints
 * @note   Reentrant, no state.
 */
static inline uint32 Main_TickSupervision(uint32 last, uint32 now, uint32 period)
{
    if ((last == 0u) || ((now - last) >= (2u * period))) {
        return now;
    }
    return last + period;
}

/**
 * @brief  Call a 1 ms tick function once for every millisecond of a slower loop
 * @param  tick      tick function, e.g. Rte_MainFunction
 * @param  elapsed   loop period in ms
 */
static inline void Main_TickRunMs(void (*tick)(void), uint32 elapsed)
{
    uint32 i;
    for (i = 0u; i < elapsed; i++) {
        tick();
    }
}

#endif /* MAIN_TICK_H */
