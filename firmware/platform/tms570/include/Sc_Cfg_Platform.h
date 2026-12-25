/**
 * @file    Sc_Cfg_Platform.h
 * @brief   SC platform-specific constants — TMS570 target (bare metal)
 * @date    2026-03-10
 *
 * @details Timing constants for real hardware.
 *          Selected via -I path ordering in Makefile (TMS570 build).
 *          POSIX version: firmware/sc/cfg/platform_posix/Sc_Cfg_Platform.h
 *
 * @copyright Taktflow Systems 2026
 */
#ifndef SC_CFG_PLATFORM_H
#define SC_CFG_PLATFORM_H

/* Heartbeat timeout: 60ms production (SD-02, two lost 20ms heartbeats tolerated), 500ms HIL (bridge jitter) */
#ifndef SC_HB_TIMEOUT_TICKS
  #ifdef PLATFORM_HIL
    #define SC_HB_TIMEOUT_TICKS     50u   /* 500ms — tolerates HIL jitter */
  #else
    #define SC_HB_TIMEOUT_TICKS     6u
  #endif
#endif

/* Heartbeat confirmation: 20ms production, so the relay opens 80ms after the last heartbeat (SG-008), 100ms HIL */
#ifndef SC_HB_CONFIRM_TICKS
  #ifdef PLATFORM_HIL
    #define SC_HB_CONFIRM_TICKS     10u
  #else
    #define SC_HB_CONFIRM_TICKS     2u
  #endif
#endif

/* Startup grace: 2s production (SD-16, peers send after about 500ms), 10s HIL (Docker vECUs) */
#ifndef SC_HB_STARTUP_GRACE_TICKS
  #ifdef PLATFORM_HIL
    #define SC_HB_STARTUP_GRACE_TICKS 1000u  /* 10s — wait for Docker vECUs */
  #else
    #define SC_HB_STARTUP_GRACE_TICKS 200u
  #endif
#endif

/* Too much current: 50ms (SD-03, SG-001 limit) */
#ifndef SC_PLAUS_DEBOUNCE_TICKS
  #define SC_PLAUS_DEBOUNCE_TICKS   5u
#endif

/** @brief  Bus silence: 200ms */
#ifndef SC_BUS_SILENCE_TICKS
  #define SC_BUS_SILENCE_TICKS      20u
#endif

/* Creep debounce: 30ms production (SD-11), 800ms HIL (simulated motor) */
#ifndef SC_CREEP_DEBOUNCE_CYCLES
  #ifdef PLATFORM_HIL
    #define SC_CREEP_DEBOUNCE_CYCLES 80u
  #else
    #define SC_CREEP_DEBOUNCE_CYCLES 3u
  #endif
#endif

/* Motor_Current lost: 100ms production (SD-06), 500ms HIL like the heartbeats */
#ifndef SC_MOTORCUR_LOST_TICKS
  #ifdef PLATFORM_HIL
    #define SC_MOTORCUR_LOST_TICKS  50u
  #else
    #define SC_MOTORCUR_LOST_TICKS  10u
  #endif
#endif

/* Vehicle_State lost: 200ms production (SD-06), 500ms HIL */
#ifndef SC_VEHSTATE_LOST_TICKS
  #ifdef PLATFORM_HIL
    #define SC_VEHSTATE_LOST_TICKS  50u
  #else
    #define SC_VEHSTATE_LOST_TICKS  20u
  #endif
#endif

/** @brief  E2E failures in a row before the relay opens: 3 production, 100 HIL */
#ifndef SC_E2E_MAX_CONSEC_FAIL
  #ifdef PLATFORM_HIL
    #define SC_E2E_MAX_CONSEC_FAIL  100u
  #else
    #define SC_E2E_MAX_CONSEC_FAIL  3u
  #endif
#endif

/** @brief  E2E boot grace: 50ms production, 10s HIL */
#ifndef SC_E2E_GRACE_TICKS
  #ifdef PLATFORM_HIL
    #define SC_E2E_GRACE_TICKS      1000u
  #else
    #define SC_E2E_GRACE_TICKS      5u
  #endif
#endif

/* HIL: gs_usb and vECU jitter, so frames are taken and the alive counter is not judged */
#ifndef SC_E2E_ACCEPT_ALL
  #ifdef PLATFORM_HIL
    #define SC_E2E_ACCEPT_ALL       TRUE
  #else
    #define SC_E2E_ACCEPT_ALL       FALSE
  #endif
#endif
#ifndef SC_E2E_CHECK_ALIVE
  #ifdef PLATFORM_HIL
    #define SC_E2E_CHECK_ALIVE      FALSE
  #else
    #define SC_E2E_CHECK_ALIVE      TRUE
  #endif
#endif
#ifndef SC_E2E_REPORT_FAILURE
  #define SC_E2E_REPORT_FAILURE     TRUE
#endif
#ifndef SC_E2E_CLEAR_LATCH_ON_VALID
  #define SC_E2E_CLEAR_LATCH_ON_VALID FALSE
#endif

#endif /* SC_CFG_PLATFORM_H */
