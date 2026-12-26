/**
 * @file    main.c
 * @brief   FZC main entry point — BSW init, self-test, 10ms tick loop
 * @date    2026-02-23
 *
 * @safety_req SWR-FZC-025 to SWR-FZC-032
 * @traces_to  SSR-FZC-019 to SSR-FZC-024, TSR-046, TSR-047, TSR-048
 *
 * @details  Initializes system clock, MPU, all BSW modules (including UART
 *           for TFMini-S lidar), all SWCs (Steering, Brake, Lidar, Heartbeat,
 *           FzcSafety, Buzzer), runs 7-item self-test, then enters the main
 *           loop which dispatches the RTE scheduler from a 1ms SysTick.
 *
 *           Self-test items (SWR-FZC-025):
 *           1. Servo neutral — steering PWM centers, brake releases
 *           2. SPI sensor — AS5048A steering angle sensor responds
 *           3. UART lidar handshake — TFMini-S UART data arrives
 *           4. CAN loopback — CAN controller self-test
 *           5. MPU verify — MPU regions configured correctly
 *           6. Stack canary — stack overflow detection planted
 *           7. RAM pattern — memory integrity check
 *
 * @standard AUTOSAR, ISO 26262 Part 6
 * @copyright Taktflow Systems 2026
 */
#include "Main_Tick.h"
#include "Std_Types.h"
#include "Fzc_Cfg.h"

/* ==================================================================
 * BSW Module Headers
 * ================================================================== */

#include "Adc.h"
#include "Can.h"
#include "CanIf.h"
#include "Com.h"
#include "PduR.h"
#include "E2E.h"
#include "Dem.h"
#include "WdgM.h"
#include "BswM.h"
#include "CanTp.h"
#include "Dcm.h"
#include "Rte.h"
#include "Pwm.h"
#include "Dio.h"
#include "IoHwAb.h"
#include "Spi.h"
#include "Uart.h"
#include "CanSM.h"
#include "FiM.h"
#include "Xcp.h"
#include "SchM_Timing.h"

/* ==================================================================
 * SWC Headers
 * ================================================================== */

#include "Swc_Steering.h"
#include "Swc_Brake.h"
#include "Swc_Lidar.h"
#include "Swc_Heartbeat.h"
#include "Swc_FzcCom.h"
#include "Swc_FzcSafety.h"
#include "Swc_FzcCanMonitor.h"
#include "Swc_Buzzer.h"
#include "Swc_FzcSensorFeeder.h"

/* ==================================================================
 * Det-based debug tracing (replaces DBG_LOG macro)
 * ================================================================== */

#include "Det.h"

/* ==================================================================
 * CMSIS-RTOS2 (ThreadX backend via CMSIS adapter)
 * ================================================================== */

/* ==================================================================
 * Hardware Abstraction Interface (declared in Main_Hw.h, MISRA 8.5)
 * ================================================================== */

#include "Main_Hw.h"

#ifdef USE_THREADX
#include "tx_api.h"

/* ThreadX timer callback prototypes — callbacks are registered by the
 * platform layer (tx_stubs.c). Declared here so a compatible declaration
 * is visible at the external definitions below (MISRA 8.4). */
void Timer_1ms_Callback(ULONG arg);
void Timer_10ms_Callback(ULONG arg);
void Timer_100ms_Callback(ULONG arg);
void Timer_5s_Callback(ULONG arg);
#endif

#ifdef USE_OSEK
#include "Os_Cfg_Fzc.h"   /* generated kernel config (S-OS-11) */
#include "Os_TaskMap.h"
#include "Os_Port.h"
#include "Os_FaultRecord.h"   /* S-OS-31-FIX-07 boot forensics */
#endif

/* ==================================================================
 * External Configuration (defined in cfg/ files)
 * ================================================================== */

/* cppcheck-suppress-begin misra-c2012-8.4 ; extern declarations of generated
 * config objects (definitions live in generated cfg sources) — these are
 * declarations, not definitions */
extern const Rte_ConfigType  fzc_rte_config;
extern const Com_ConfigType  fzc_com_config;
extern const CanTp_ConfigType fzc_cantp_config;
extern const Dcm_ConfigType  fzc_dcm_config;
/* cppcheck-suppress-end misra-c2012-8.4 */

/* ==================================================================
 * Static Configuration Constants
 * ================================================================== */

/** CAN driver configuration — 500 kbps, controller 0 */
static const Can_ConfigType can_config = {
    .baudrate     = 500000u,
    .controllerId = 0u,
};

/* CanIf config — use GENERATED routing table from CanIf_Cfg_Fzc.c
 * DO NOT hand-write CAN ID routing here. All routing is generated from
 * DBC → ARXML → codegen. */
/* cppcheck-suppress misra-c2012-8.4 ; extern declaration of generated config object — not a definition */
extern const CanIf_ConfigType fzc_canif_config;
#define canif_config fzc_canif_config

/* PduR config — use GENERATED routing table from PduR_Cfg_Fzc.c
 * DO NOT hand-write routing tables here. All routing is generated from
 * DBC → ARXML → codegen. The generated config includes XCP, UDS, and
 * all Com RX PDU routing. */
/* cppcheck-suppress misra-c2012-8.4 ; extern declaration of generated config object — not a definition */
extern const PduR_ConfigType fzc_pdur_config;

/** SPI driver configuration — AS5048A steering angle sensor */
static const Spi_ConfigType spi_config = {
    .clockSpeed   = 1000000u,   /* 1 MHz SPI clock              */
    .cpol         = 0u,         /* Clock idle low                */
    .cpha         = 1u,         /* Sample on trailing edge       */
    .dataWidth    = 16u,        /* 16-bit transfers              */
    .numChannels  = 1u,         /* Ch 0: steering                */
};

/** ADC group configuration — brake position feedback */
static const Adc_GroupConfigType adc_groups[] = {
    { .numChannels = 1u, .triggerSource = 0u },  /* Group 0: (unused)        */
    { .numChannels = 1u, .triggerSource = 0u },  /* Group 1: (unused)        */
    { .numChannels = 1u, .triggerSource = 0u },  /* Group 2: (unused)        */
    { .numChannels = 1u, .triggerSource = 0u },  /* Group 3: brake position  */
};

static const Adc_ConfigType adc_config = {
    .numGroups  = 4u,
    .groups     = adc_groups,
    .resolution = 12u,
};

/** PWM driver configuration */
static const Pwm_ChannelConfigType pwm_channels[] = {
    { .frequency = 50u, .defaultDuty = 0u, .polarity = PWM_HIGH, .idleState = PWM_LOW },  /* Ch 0: not used */
    { .frequency = 50u, .defaultDuty = 0u, .polarity = PWM_HIGH, .idleState = PWM_LOW },  /* Ch 1: steering servo */
    { .frequency = 50u, .defaultDuty = 0u, .polarity = PWM_HIGH, .idleState = PWM_LOW },  /* Ch 2: brake servo */
};

static const Pwm_ConfigType pwm_config = {
    .numChannels = 3u,
    .channels    = pwm_channels,
};

/** IoHwAb channel mapping for FZC */
static const IoHwAb_ConfigType iohwab_config = {
    .SteeringSpiChannel   = 0u,   /* SPI1 for AS5048A angle sensor */
    .SteeringCsChannel    = 0u,   /* CS pin for AS5048A            */
    .SteeringSpiSequence  = 0u,
    .SteeringServoPwmCh   = 1u,   /* TIM2_CH1 (PA0) steering servo */
    .BrakeServoPwmCh      = 2u,   /* TIM2_CH2 (PA1) brake servo    */
    .BrakePositionAdcGroup = 3u,  /* ADC group 3: brake potentiometer feedback */
    .EStopDioChannel      = 2u,
    .BuzzerDioChannel     = 8u,   /* PB8 buzzer output             */
    .WdiDioChannel        = 0u,   /* PB0 TPS3823 WDI pin           */
};

/** UART configuration for TFMini-S lidar (115200 baud, 8N1) */
static const Uart_ConfigType uart_config = {
    .baudRate  = 115200u,
    .dataBits  = 8u,
    .stopBits  = 1u,
    .parity    = 0u,   /* none */
    .timeoutMs = FZC_LIDAR_TIMEOUT_MS,
};

/** Steering SWC configuration */
static const Swc_Steering_ConfigType steering_config = {
    .plausThreshold   = FZC_STEER_PLAUS_THRESHOLD_DEG,
    .plausDebounce    = FZC_STEER_PLAUS_DEBOUNCE,
    .rateLimitDeg10ms = FZC_STEER_RATE_LIMIT_DEG_10MS,
    .cmdTimeoutMs     = FZC_STEER_CMD_TIMEOUT_MS,
    .rtcRateDegS      = FZC_STEER_RTC_RATE_DEG_S,
    .latchClearCycles = FZC_STEER_LATCH_CLEAR_CYCLES,
};

/** Brake SWC configuration */
static const Swc_Brake_ConfigType brake_config = {
    .autoTimeoutMs     = FZC_BRAKE_AUTO_TIMEOUT_MS,
    .pwmFaultThreshold = FZC_BRAKE_PWM_FAULT_THRESH,
    .faultDebounce     = FZC_BRAKE_FAULT_DEBOUNCE,
    .latchClearCycles  = FZC_BRAKE_LATCH_CLEAR_CYCLES,
    .cutoffRepeatCount = FZC_BRAKE_CUTOFF_REPEAT_COUNT,
};

/** Lidar SWC configuration */
static const Swc_Lidar_ConfigType lidar_config = {
    .warnDistCm      = FZC_LIDAR_WARN_CM,
    .brakeDistCm     = FZC_LIDAR_BRAKE_CM,
    .emergencyDistCm = FZC_LIDAR_EMERGENCY_CM,
    .timeoutMs       = FZC_LIDAR_TIMEOUT_MS,
    .stuckCycles     = FZC_LIDAR_STUCK_CYCLES,
    .rangeMinCm      = FZC_LIDAR_RANGE_MIN_CM,
    .rangeMaxCm      = FZC_LIDAR_RANGE_MAX_CM,
    .signalMin       = FZC_LIDAR_SIGNAL_MIN,
    .degradeCycles   = FZC_LIDAR_DEGRADE_CYCLES,
};

/** WdgM supervised entity configuration */
static const WdgM_SupervisedEntityConfigType wdgm_se_config[] = {
    /* id, min, max checkpoints per 100 ms cycle (100 ms / runnable period), failed cycles tolerated */
    { 0u, 9u, 11u, 3u },   /* SE 0: Swc_Steering, 10 ms */
    { 1u, 9u, 11u, 3u },   /* SE 1: Swc_Brake, 10 ms */
    { 2u, 9u, 11u, 3u },   /* SE 2: Swc_Lidar, 10 ms */
    { 3u, 9u, 11u, 3u },   /* SE 3: Swc_Heartbeat, 10 ms */
    { 4u, 9u, 11u, 3u },   /* SE 4: Swc_FzcSafety, 10 ms */
    { 5u, 9u, 11u, 5u },   /* SE 5: Swc_Buzzer, 10 ms */
};

static const WdgM_ConfigType wdgm_config = {
    .seConfig      = wdgm_se_config,
    .seCount       = (uint8)(sizeof(wdgm_se_config) / sizeof(wdgm_se_config[0])),
    .wdtDioChannel = 0u,   /* PB0 — TPS3823 WDI (also driven by Swc_FzcSafety) */
    .expiredDemEventId = (uint8)FZC_DTC_WATCHDOG_FAIL,
};

/* ==================================================================
 * BswM Mode Actions (placeholder callbacks)
 * ================================================================== */

static void BswM_Action_Run(void)
{
    /* Enable steering servo, brake servo outputs */
}

static void BswM_Action_SafeStop(void)
{
    /* Center steering, apply max brake, disable motor cutoff */
}

static void BswM_Action_Shutdown(void)
{
    /* Disable all servo outputs, stop watchdog feed */
}

static const BswM_ModeActionType bswm_actions[] = {
    { BSWM_RUN,       BswM_Action_Run      },
    { BSWM_SAFE_STOP, BswM_Action_SafeStop },
    { BSWM_SHUTDOWN,  BswM_Action_Shutdown  },
};

static const BswM_ConfigType bswm_config = {
    .ModeActions = bswm_actions,
    .ActionCount = (uint8)(sizeof(bswm_actions) / sizeof(bswm_actions[0])),
};

/* ==================================================================
 * Self-Test Sequence (SWR-FZC-025)
 * ================================================================== */

#ifndef PLATFORM_HIL
/* The boot test runs once and Dem confirms only after several reports */
static void Main_ReportBootFault(Dem_EventIdType id)
{
    uint8 r;

    for (r = 0u; r < (uint8)DEM_DEBOUNCE_FAIL_THRESHOLD; r++) {
        Dem_ReportErrorStatus(id, DEM_EVENT_STATUS_FAILED);
    }
}
#endif /* !PLATFORM_HIL */

/**
 * @brief  Run FZC power-on self-test sequence (7 items)
 * @return FZC_SELF_TEST_PASS if all tests pass, FZC_SELF_TEST_FAIL otherwise
 *
 * @safety_req SWR-FZC-025
 * @traces_to  SSR-FZC-019
 */
#ifndef PLATFORM_HIL
static uint8 Main_RunSelfTest(void)
{
    /* Item 1: Plant stack canary for stack overflow detection */
    Main_Hw_PlantStackCanary();

#ifndef PLATFORM_HIL
    /* Item 2: Servo neutral — steering centers, brake releases */
    if (Main_Hw_ServoNeutralTest() != E_OK)
    {
        Main_ReportBootFault(FZC_DTC_SELF_TEST_FAIL);
        return FZC_SELF_TEST_FAIL;
    }

    /* Item 3: SPI sensor — AS5048A steering angle sensor responds */
    if (Main_Hw_SpiSensorTest() != E_OK)
    {
        Main_ReportBootFault(FZC_DTC_STEER_SPI_FAIL);
        return FZC_SELF_TEST_FAIL;
    }

    /* Item 4: UART lidar handshake — TFMini-S data arrives */
    if (Main_Hw_UartLidarTest() != E_OK)
    {
        /* SWR-FZC-025 item 3: go on, the lidar runnable stops the vehicle with its safe default of 0 cm */
        Main_ReportBootFault(FZC_DTC_LIDAR_TIMEOUT);
    }
#endif /* !PLATFORM_HIL — sensors not present on HIL bench */

    /* Item 5: CAN loopback — CAN controller self-test */
    if (Main_Hw_CanLoopbackTest() != E_OK)
    {
        Main_ReportBootFault(FZC_DTC_CAN_BUS_OFF);
        return FZC_SELF_TEST_FAIL;
    }

    /* Item 6: MPU verify — memory protection regions configured */
    if (Main_Hw_MpuVerifyTest() != E_OK)
    {
        Main_ReportBootFault(FZC_DTC_SELF_TEST_FAIL);
        return FZC_SELF_TEST_FAIL;
    }

    /* Item 7: RAM pattern — memory integrity check */
    if (Main_Hw_RamPatternTest() != E_OK)
    {
        Det_ReportRuntimeError(DET_MODULE_FZC_MAIN, 0u, MAIN_API_SELF_TEST, DET_E_DBG_SELF_TEST_FAIL);
        Main_ReportBootFault(FZC_DTC_SELF_TEST_FAIL);
        return FZC_SELF_TEST_FAIL;
    }

    Det_ReportRuntimeError(DET_MODULE_FZC_MAIN, 0u, MAIN_API_SELF_TEST, DET_E_DBG_SELF_TEST_PASS);
    return FZC_SELF_TEST_PASS;
}
#endif /* !PLATFORM_HIL */

/* ==================================================================
 * Tick Counters
 * ================================================================== */

static volatile uint32 tick_us;

/* ==================================================================
 * ThreadX Timer Callbacks (USE_THREADX only)
 * ================================================================== */

#ifdef USE_THREADX

/**
 * @brief  1ms periodic timer callback — RTE scheduler dispatch
 * @param  arg  unused (ThreadX timer callback signature: ULONG)
 *
 * @note   Executes in ThreadX timer thread context.
 *         Dispatches all RTE runnables configured at 1ms period.
 */
void Timer_1ms_Callback(ULONG arg)
{
    (void)arg;
    Rte_MainFunction();
}

/**
 * @brief  10ms periodic timer callback — Dcm, BswM, UART
 * @param  arg  unused
 *
 * @note   Executes in ThreadX timer thread context.
 */
void Timer_10ms_Callback(ULONG arg)
{
    (void)arg;
    Dcm_MainFunction();
    BswM_MainFunction();
    CanSM_MainFunction();
    Uart_MainFunction();
}

/**
 * @brief  100ms periodic timer callback — WdgM, Dem, FiM
 * @param  arg  unused
 *
 * @note   Executes in timer service thread context.
 */
void Timer_100ms_Callback(ULONG arg)
{
    (void)arg;
    WdgM_MainFunction();
    Dem_MainFunction();
}

/**
 * @brief  5s periodic timer callback — debug status print
 * @param  arg  unused
 *
 * @note   Calls Main_Hw_DebugPrintStatus with current kernel tick.
 *         UART print on STM32, no-op on POSIX.
 */
void Timer_5s_Callback(ULONG arg)
{
    (void)arg;
    Main_Hw_DebugPrintStatus(Main_Hw_GetTick());
}

#endif /* USE_THREADX */

/* ==================================================================
 * OSEK task map (USE_OSEK only — S-OS-22 STM32 cutover)
 *
 * Bridges the legacy super-loop BSW slots into the generated period
 * tasks. Each generated task body (Rte_TaskBodies_Fzc.c) runs
 * Os_TaskMap_RunMappedFunctions() BEFORE its RTE runnables, preserving
 * the legacy slot-before-RTE order within each period group. Array
 * order preserves the legacy call order within a slot. The idle entry
 * binds the legacy Main_Hw_Wfi to the generated idle task's hook loop.
 * ================================================================== */

#ifdef USE_OSEK

/** @brief 5 s debug slot wrapper — legacy loop passed tick_us */
static void Main_Os_DebugPrintStatus(void)
{
    Main_Hw_DebugPrintStatus(Main_Hw_GetTick());
}

/* Registered once via Os_TaskMap_SetTable() before StartOS.
 * Os_TaskMapEntryType is a new-module config (not a generated
 * CanIf/PduR/Com table — development-discipline rule 1). */
static const Os_TaskMapEntryType fzc_os_task_map[] = {
    /* Name, MainFunction, MappedTask, PeriodTicks */
    /* legacy 10 ms slot (super-loop order) */
    { "CanTp_MainFunction",       CanTp_MainFunction,       OS_TASK_FZC_10MS,     10u },
    { "Dcm_MainFunction",         Dcm_MainFunction,         OS_TASK_FZC_10MS,     10u },
    { "BswM_MainFunction",        BswM_MainFunction,        OS_TASK_FZC_10MS,     10u },
    { "CanSM_MainFunction",       CanSM_MainFunction,       OS_TASK_FZC_10MS,     10u },
    { "Uart_MainFunction",        Uart_MainFunction,        OS_TASK_FZC_10MS,     10u },
    /* legacy 100 ms slot */
    { "WdgM_MainFunction",        WdgM_MainFunction,        OS_TASK_FZC_100MS,   100u },
    { "Dem_MainFunction",         Dem_MainFunction,         OS_TASK_FZC_100MS,   100u },
    /* legacy 5 s debug slot */
    { "Main_Hw_DebugPrintStatus", Main_Os_DebugPrintStatus, OS_TASK_FZC_5000MS, 5000u },
    /* legacy idle WFI (generated idle task hook loop) */
    { "Main_Hw_Wfi",              Main_Hw_Wfi,              OS_TASK_FZC_IDLE,      0u },
};
#define FZC_OS_TASK_MAP_COUNT \
    ((uint8)(sizeof(fzc_os_task_map) / sizeof(fzc_os_task_map[0])))

#endif /* USE_OSEK */

/* ==================================================================
 * Main Entry Point
 * ================================================================== */

/**
 * @brief  FZC main function — init, self-test, main loop
 *
 * @safety_req SWR-FZC-025 to SWR-FZC-032
 * @traces_to  SSR-FZC-019 to SSR-FZC-024, TSR-046, TSR-047, TSR-048
 */
int main(void)
{
#if !defined(USE_THREADX) && !defined(USE_OSEK)
    uint32 last_1ms_us   = 0u;
    uint32 last_10ms_us  = 0u;
    uint32 last_100ms_us = 0u;
    uint32 last_5s_us    = 0u;
#endif
    uint8  self_test_result;

    /* ---- Step 1: Hardware initialization ---- */
    Main_Hw_SystemClockInit();
    Main_Hw_MpuConfig();

    /* ---- Step 2: BSW module initialization (order matters) ---- */
    Can_Init(&can_config);
    Det_ReportRuntimeError(DET_MODULE_FZC_MAIN, 0u, MAIN_API_INIT, DET_E_DBG_CAN_INIT_OK);
    CanIf_Init(&canif_config);
    PduR_Init(&fzc_pdur_config);
    Com_Init(&fzc_com_config);
    E2E_Init();
    Dem_Init(NULL_PTR);
    Dem_SetEcuId(FZC_ECU_ID);                              /* 0x02 — FZC ECU ID */
    Dem_SetBroadcastPduId(FZC_COM_TX_DTC_BROADCAST);       /* CanIf TX for 0x500 */

    /* New BSW modules (Phase 4) */
    {
        static const CanSM_ConfigType fzc_cansm_cfg = { 10u, 5u, 1000u, 10u };
        static const Xcp_ConfigType fzc_xcp_cfg = {
            .RxPduId = FZC_COM_RX_XCP_REQ_FZC,
            .TxPduId = FZC_COM_TX_XCP_RESP_FZC,
        };
        CanSM_Init(&fzc_cansm_cfg);
        Xcp_Init(&fzc_xcp_cfg);
        SchM_TimingInit();
    }

    /* Remap DTC codes from CVC-centric defaults to FZC-specific codes */
    Dem_SetDtcCode(FZC_DTC_STEER_PLAUSIBILITY, 0x00D001u); /* Steering plausibility */
    Dem_SetDtcCode(FZC_DTC_STEER_RANGE,        0x00D002u); /* Steering range */
    Dem_SetDtcCode(FZC_DTC_STEER_RATE,         0x00D003u); /* Steering rate */
    Dem_SetDtcCode(FZC_DTC_STEER_TIMEOUT,      0x00D004u); /* Steering timeout */
    Dem_SetDtcCode(FZC_DTC_STEER_SPI_FAIL,     0x00D005u); /* SPI sensor fail */
    Dem_SetDtcCode(FZC_DTC_BRAKE_FAULT,        0x00D101u); /* Brake fault */
    Dem_SetDtcCode(FZC_DTC_BRAKE_TIMEOUT,      0x00D102u); /* Brake timeout */
    Dem_SetDtcCode(FZC_DTC_BRAKE_PWM_FAIL,     0x00D103u); /* Brake PWM fail */
    Dem_SetDtcCode(FZC_DTC_LIDAR_TIMEOUT,      0x00D201u); /* Lidar timeout */
    Dem_SetDtcCode(FZC_DTC_LIDAR_CHECKSUM,     0x00D202u); /* Lidar checksum */
    Dem_SetDtcCode(FZC_DTC_LIDAR_STUCK,        0x00D203u); /* Lidar stuck */
    Dem_SetDtcCode(FZC_DTC_LIDAR_SIGNAL_LOW,   0x00D204u); /* Lidar signal low */
    Dem_SetDtcCode(FZC_DTC_CAN_BUS_OFF,        0x00D301u); /* CAN bus-off */
    Dem_SetDtcCode(FZC_DTC_SELF_TEST_FAIL,     0x00D401u); /* Self-test fail */
    Dem_SetDtcCode(FZC_DTC_WATCHDOG_FAIL,      0x00D402u); /* Watchdog fail */
    Dem_SetDtcCode(FZC_DTC_BRAKE_OSCILLATION,  0x00D104u); /* Brake oscillation */

    WdgM_Init(&wdgm_config);
    BswM_Init(&bswm_config);
    CanTp_Init(&fzc_cantp_config);
    Dcm_Init(&fzc_dcm_config);
    Spi_Init(&spi_config);
    Adc_Init(&adc_config);
    Pwm_Init(&pwm_config);   /* without these two the drivers refuse every output write */
    Dio_Init();
    IoHwAb_Init(&iohwab_config);
    Uart_Init(&uart_config);   /* UART for TFMini-S lidar */
    Rte_Init(&fzc_rte_config);
    Det_ReportRuntimeError(DET_MODULE_FZC_MAIN, 0u, MAIN_API_INIT, DET_E_DBG_BSW_INIT_OK);

    /* ---- Step 3: SWC initialization ---- */
    Swc_Steering_Init(&steering_config);
    Swc_Brake_Init(&brake_config);
    Swc_Lidar_Init(&lidar_config);
    Swc_Heartbeat_Init();
    Swc_FzcCom_Init();
    Swc_FzcCanMonitor_Init();
    Swc_FzcSafety_Init();
    Swc_Buzzer_Init();
    Swc_FzcSensorFeeder_Init();
    Det_ReportRuntimeError(DET_MODULE_FZC_MAIN, 0u, MAIN_API_INIT, DET_E_DBG_SWC_INIT_OK);

    /* ---- Step 4: Self-test sequence (7 items, SWR-FZC-025) ---- */
#ifdef PLATFORM_HIL
    self_test_result = FZC_SELF_TEST_PASS;  /* HIL: skip all self-tests */
#else
    self_test_result = Main_RunSelfTest();
#endif

    /* Write self-test result to RTE for Swc_FzcSafety */
    (void)Rte_Write(FZC_SIG_SELF_TEST_RESULT, (uint32)self_test_result);

    /* ---- Step 5: Start CAN controller ---- */
    (void)Can_SetControllerMode(0u, CAN_CS_STARTED);

    /* ---- Step 6: Request BSW RUN mode (if self-test passed) ---- */
    if (self_test_result == FZC_SELF_TEST_PASS)
    {
        (void)BswM_RequestMode(0u, BSWM_RUN);
        Det_ReportRuntimeError(DET_MODULE_FZC_MAIN, 0u, MAIN_API_RUN, DET_E_DBG_STATE_RUN);
    }

    /* ---- Step 7: Start SysTick (1ms period = 1000us) ---- */
    /* SysTick needed for HAL timeouts during init.
     * ThreadX will reconfigure SysTick in _tx_initialize_low_level.S later. */
    Main_Hw_SysTickInit(1000u);
    Det_ReportRuntimeError(DET_MODULE_FZC_MAIN, 0u, MAIN_API_RUN, DET_E_DBG_SYSTICK_START);

    /* ---- Step 8: Main loop / RTOS kernel ---- */

#ifdef USE_THREADX
    /* Start ThreadX kernel — never returns.
     * Timers created in tx_application_define() (tx_stubs.c). */
    tx_kernel_enter();
#elif defined(USE_OSEK)
    /* OSEK SC3 kernel boot (S-OS-22 STM32 cutover, build-level; on-target
     * bringup is S-OS-31). Port init -> generated config -> StartOS. The
     * generated idle task (autostarted) starts the period schedule tables
     * from task context and loops on the task-map idle hook (Main_Hw_Wfi).
     *
     * Fail-closed: Os_Configure wipes all kernel tables on rejection, so
     * a bad config can never be partially applied. The reaction mirrors
     * the self-test-failure idiom (Det + Dem), then parks the ECU in WFI
     * WITHOUT starting any scheduler — WdgM_MainFunction never runs, the
     * external watchdog starves and forces the safe state. */
    {
        StatusType os_status;

        /* S-OS-31-FIX-07: dump + clear any prior fault record and the
         * RCC_CSR reset flags before the kernel starts (memo section 8.5). */
        Os_FaultRecord_BootReport();

        Os_PortTargetInit();
        Os_TaskMap_SetTable(fzc_os_task_map, FZC_OS_TASK_MAP_COUNT);
        os_status = Os_Configure(&fzc_os_config);
        if (os_status != E_OK)
        {
            Det_ReportRuntimeError(DET_MODULE_FZC_MAIN, 0u, MAIN_API_RUN, DET_E_DBG_OS_CONFIG_FAIL);
            Dem_ReportErrorStatus(FZC_DTC_SELF_TEST_FAIL, DEM_EVENT_STATUS_FAILED);
            for (;;)
            {
                Main_Hw_Wfi();
            }
        }
        StartOS(OSDEFAULTAPPMODE);  /* never returns */
    }
#else
    /* Original bare-metal polling loop */
    for (;;)
    {
        Main_Hw_Wfi();

        tick_us = Main_Hw_GetTick();

        /* 1ms task: RTE scheduler (dispatches runnables internally)
         * Main_Hw_GetTick() returns microseconds; 1ms = 1000us */
        while ((tick_us - last_1ms_us) >= 1000u)
        {
            last_1ms_us = Main_TickAdvance(last_1ms_us, tick_us, 1000u);
            Rte_MainFunction();
        }

        /* 10ms tasks: CanTp, Dcm, BswM, UART timeout monitoring */
        if ((tick_us - last_10ms_us) >= 10000u)
        {
            last_10ms_us = Main_TickAdvance(last_10ms_us, tick_us, 10000u);
            CanTp_MainFunction();
            Dcm_MainFunction();
            BswM_MainFunction();
            CanSM_MainFunction();
            Uart_MainFunction();
        }

        /* 100ms tasks: WdgM, Dem (DTC broadcast) */
        if ((tick_us - last_100ms_us) >= 100000u)
        {
            last_100ms_us = Main_TickSupervision(last_100ms_us, tick_us, 100000u);
            WdgM_MainFunction();
            Dem_MainFunction();
        }

        /* 5s debug task: platform-specific status print (UART on STM32, no-op on POSIX) */
        if ((tick_us - last_5s_us) >= 5000000u)
        {
            last_5s_us = Main_TickAdvance(last_5s_us, tick_us, 5000000u);
            Main_Hw_DebugPrintStatus(tick_us);
        }
    }
#endif /* USE_THREADX / USE_OSEK / legacy loop */

    /* MISRA: unreachable but satisfies compiler */
    return 0;
}
