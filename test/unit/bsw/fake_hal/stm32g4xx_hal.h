/* Host stand-in for the parts of the STM32G4 HAL that Can_Hw_STM32.c uses */
#ifndef FAKE_STM32G4XX_HAL_H
#define FAKE_STM32G4XX_HAL_H
#include <stdint.h>

typedef enum { HAL_OK = 0, HAL_ERROR = 1 } HAL_StatusTypeDef;
typedef struct { uint32_t TXBTO, PSR, ECR; } FDCAN_GlobalTypeDef;
typedef struct {
    uint32_t ClockDivider, FrameFormat, Mode, AutoRetransmission, TransmitPause, ProtocolException;
    uint32_t NominalPrescaler, NominalSyncJumpWidth, NominalTimeSeg1, NominalTimeSeg2;
    uint32_t DataPrescaler, DataSyncJumpWidth, DataTimeSeg1, DataTimeSeg2;
    uint32_t StdFiltersNbr, ExtFiltersNbr, TxFifoQueueMode;
} FDCAN_InitTypeDef;
typedef struct { FDCAN_GlobalTypeDef* Instance; FDCAN_InitTypeDef Init; } FDCAN_HandleTypeDef;
typedef struct { uint32_t IdType, FilterIndex, FilterType, FilterConfig, FilterID1, FilterID2; } FDCAN_FilterTypeDef;
typedef struct {
    uint32_t Identifier, IdType, TxFrameType, DataLength, ErrorStateIndicator, BitRateSwitch, FDFormat,
             TxEventFifoControl, MessageMarker;
} FDCAN_TxHeaderTypeDef;
typedef struct { uint32_t Identifier, DataLength; } FDCAN_RxHeaderTypeDef;
typedef struct { uint32_t BusOff, LastErrorCode; } FDCAN_ProtocolStatusTypeDef;
typedef struct { uint32_t TxErrorCnt, RxErrorCnt; } FDCAN_ErrorCountersTypeDef;
typedef struct { uint32_t PeriphClockSelection, FdcanClockSelection; } RCC_PeriphCLKInitTypeDef;

extern FDCAN_GlobalTypeDef fake_fdcan1;
#define FDCAN1 (&fake_fdcan1)

enum {
    FDCAN_DLC_BYTES_0, FDCAN_DLC_BYTES_1, FDCAN_DLC_BYTES_2, FDCAN_DLC_BYTES_3, FDCAN_DLC_BYTES_4,
    FDCAN_DLC_BYTES_5, FDCAN_DLC_BYTES_6, FDCAN_DLC_BYTES_7, FDCAN_DLC_BYTES_8
};
#define FDCAN_STANDARD_ID 0u
#define FDCAN_FILTER_MASK 2u
#define FDCAN_FILTER_TO_RXFIFO0 1u
#define FDCAN_ACCEPT_IN_RX_FIFO0 0u
#define FDCAN_REJECT 2u
#define FDCAN_REJECT_REMOTE 1u
#define FDCAN_DATA_FRAME 0u
#define FDCAN_ESI_ACTIVE 0u
#define FDCAN_BRS_OFF 0u
#define FDCAN_CLASSIC_CAN 0u
#define FDCAN_NO_TX_EVENTS 0u
#define FDCAN_RX_FIFO0 0u
#define FDCAN_CLOCK_DIV1 0u
#define FDCAN_FRAME_CLASSIC 0u
#define FDCAN_MODE_NORMAL 0u
#define FDCAN_MODE_INTERNAL_LOOPBACK 3u
#define FDCAN_TX_FIFO_OPERATION 0u
#define FDCAN_TX_QUEUE_OPERATION 1u
#define ENABLE 1u
#define DISABLE 0u
#define RCC_PERIPHCLK_FDCAN 1u
#define RCC_FDCANCLKSOURCE_PCLK1 2u

HAL_StatusTypeDef HAL_RCCEx_PeriphCLKConfig(RCC_PeriphCLKInitTypeDef* p);
HAL_StatusTypeDef HAL_FDCAN_Init(FDCAN_HandleTypeDef* h);
HAL_StatusTypeDef HAL_FDCAN_ConfigFilter(FDCAN_HandleTypeDef* h, FDCAN_FilterTypeDef* f);
HAL_StatusTypeDef HAL_FDCAN_ConfigGlobalFilter(FDCAN_HandleTypeDef* h, uint32_t a, uint32_t b, uint32_t c, uint32_t d);
HAL_StatusTypeDef HAL_FDCAN_Start(FDCAN_HandleTypeDef* h);
HAL_StatusTypeDef HAL_FDCAN_DeInit(FDCAN_HandleTypeDef* h);
uint32_t HAL_FDCAN_GetState(FDCAN_HandleTypeDef* h);
uint32_t HAL_GetTick(void);
HAL_StatusTypeDef HAL_FDCAN_Stop(FDCAN_HandleTypeDef* h);
HAL_StatusTypeDef HAL_FDCAN_AddMessageToTxFifoQ(FDCAN_HandleTypeDef* h, FDCAN_TxHeaderTypeDef* t, uint8_t* data);
uint32_t HAL_FDCAN_GetLatestTxFifoQRequestBuffer(FDCAN_HandleTypeDef* h);
uint32_t HAL_FDCAN_IsTxBufferMessagePending(FDCAN_HandleTypeDef* h, uint32_t buffers);
HAL_StatusTypeDef HAL_FDCAN_AbortTxRequest(FDCAN_HandleTypeDef* h, uint32_t buffers);
uint32_t HAL_FDCAN_GetRxFifoFillLevel(FDCAN_HandleTypeDef* h, uint32_t fifo);
HAL_StatusTypeDef HAL_FDCAN_GetRxMessage(FDCAN_HandleTypeDef* h, uint32_t fifo, FDCAN_RxHeaderTypeDef* r, uint8_t* data);
HAL_StatusTypeDef HAL_FDCAN_GetProtocolStatus(FDCAN_HandleTypeDef* h, FDCAN_ProtocolStatusTypeDef* s);
HAL_StatusTypeDef HAL_FDCAN_GetErrorCounters(FDCAN_HandleTypeDef* h, FDCAN_ErrorCountersTypeDef* c);
#endif
