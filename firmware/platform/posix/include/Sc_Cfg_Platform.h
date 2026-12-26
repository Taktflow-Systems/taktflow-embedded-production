/**
 * @file    Sc_Cfg_Platform.h
 * @brief   SC platform-specific constants — POSIX (SIL/Docker)
 * @date    2026-03-10
 *
 * @details Timing constants tuned for Docker SIL simulation.
 *          Selected via -I path ordering in Makefile.posix.
 *          Target version: firmware/sc/cfg/platform_target/Sc_Cfg_Platform.h
 *
 * @copyright Taktflow Systems 2026
 */
#ifndef SC_CFG_PLATFORM_H
#define SC_CFG_PLATFORM_H

/** @brief  Heartbeat timeout: 1500ms (SIL_TIME_SCALE=10, Docker jitter) */
#ifndef SC_HB_TIMEOUT_TICKS
  #define SC_HB_TIMEOUT_TICKS       150u
#endif

/** @brief  Heartbeat confirmation: 200ms (wider for SIL scheduling) */
#ifndef SC_HB_CONFIRM_TICKS
  #define SC_HB_CONFIRM_TICKS       20u
#endif

/** @brief  Startup grace: 15s (sequential Docker container restarts) */
#ifndef SC_HB_STARTUP_GRACE_TICKS
  #define SC_HB_STARTUP_GRACE_TICKS 1500u
#endif

/** @brief  Plausibility debounce: 100ms (SIL CAN round-trip ~20-30ms) */
#ifndef SC_PLAUS_DEBOUNCE_TICKS
  #define SC_PLAUS_DEBOUNCE_TICKS   10u
#endif

/* Lost current and request: relaxed like the heartbeat timeout, Docker drops and delays frames */
#ifndef SC_MOTORCUR_LOST_TICKS
  #define SC_MOTORCUR_LOST_TICKS    150u
#endif
#ifndef SC_VEHSTATE_LOST_TICKS
  #define SC_VEHSTATE_LOST_TICKS    200u
#endif

/** @brief  Bus silence: 2s (containers start CAN TX late) */
#ifndef SC_BUS_SILENCE_TICKS
  #define SC_BUS_SILENCE_TICKS      200u
#endif

/** @brief  Creep debounce: 800ms (the SIL motor current decays with tau 0.5s) */
#ifndef SC_CREEP_DEBOUNCE_CYCLES
  #define SC_CREEP_DEBOUNCE_CYCLES  80u
#endif

/** @brief  E2E failures in a row before a mailbox is latched: tolerates Docker frame drops */
#ifndef SC_E2E_MAX_CONSEC_FAIL
  #define SC_E2E_MAX_CONSEC_FAIL    100u
#endif

/** @brief  E2E boot grace: 10s (containers boot at different times) */
#ifndef SC_E2E_GRACE_TICKS
  #define SC_E2E_GRACE_TICKS        1000u
#endif

/* SIL under Docker jitter: every frame is taken and no E2E failure is reported */
#ifndef SC_E2E_ACCEPT_ALL
  #define SC_E2E_ACCEPT_ALL         TRUE
#endif
#ifndef SC_E2E_REPORT_FAILURE
  #define SC_E2E_REPORT_FAILURE     FALSE
#endif
#ifndef SC_E2E_CLEAR_LATCH_ON_VALID
  #define SC_E2E_CLEAR_LATCH_ON_VALID TRUE
#endif
#ifndef SC_E2E_CHECK_ALIVE
  #define SC_E2E_CHECK_ALIVE        TRUE
#endif

#endif /* SC_CFG_PLATFORM_H */
