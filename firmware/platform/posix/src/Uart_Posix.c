/**
 * @file    Uart_Posix.c
 * @brief   POSIX UART stub — implements Uart_Hw_* externs from Uart.h
 * @date    2026-02-23
 *
 * @details FZC uses the UART for the TFMini-S lidar. In SIL the distance of the
 *          simulated sensor arrives on CAN and is turned back into sensor frames here,
 *          so the lidar component runs its real parser, checksum and timeout.
 *
 * @safety_req SWR-BSW-010: UART Driver
 * @traces_to  SYS-050, TSR-001, TSR-015
 *
 * @copyright Taktflow Systems 2026
 */

#include "Platform_Types.h"
#include "Std_Types.h"
#include "Uart_Posix.h"

#define UART_POSIX_FRAME_LEN     9u
#define UART_POSIX_LIDAR_SIGNAL  500u   /* any value above the minimum of the lidar component */

static uint8 uart_rx[UART_POSIX_FRAME_LEN];
static uint8 uart_rx_count;
static uint8 uart_rx_pos;

/* ---- Uart_Hw_* implementations ---- */

/**
 * @brief  Initialize UART hardware (POSIX: no-op)
 * @param  baudRate  Baud rate (ignored in simulation)
 * @return E_OK always
 */
Std_ReturnType Uart_Hw_Init(uint32 baudRate)
{
    (void)baudRate;
    uart_rx_count = 0u;
    uart_rx_pos   = 0u;
    return E_OK;
}

/**
 * @brief  De-initialize UART hardware (POSIX: no-op)
 */
void Uart_Hw_DeInit(void)
{
    /* Nothing to de-init */
}

void Uart_Posix_SetLidarDistance(uint16 DistanceCm)
{
    uint8 i;

    if (DistanceCm == 0u) {
        return;
    }
    uart_rx[0] = 0x59u;
    uart_rx[1] = 0x59u;
    uart_rx[2] = (uint8)(DistanceCm & 0xFFu);
    uart_rx[3] = (uint8)(DistanceCm >> 8u);
    uart_rx[4] = (uint8)(UART_POSIX_LIDAR_SIGNAL & 0xFFu);
    uart_rx[5] = (uint8)(UART_POSIX_LIDAR_SIGNAL >> 8u);
    uart_rx[6] = 0u;
    uart_rx[7] = 0u;
    uart_rx[8] = 0u;
    for (i = 0u; i < 8u; i++) {
        uart_rx[8] = (uint8)(uart_rx[8] + uart_rx[i]);
    }
    uart_rx_count = UART_POSIX_FRAME_LEN;
    uart_rx_pos   = 0u;
}

/**
 * @brief  Get number of bytes available in RX buffer
 * @return Unread bytes of the last lidar frame
 */
uint8 Uart_Hw_GetRxCount(void)
{
    return (uint8)(uart_rx_count - uart_rx_pos);
}

/**
 * @brief  Read bytes from UART RX buffer
 * @param  Buffer    Output buffer
 * @param  Length    Maximum bytes to read
 * @param  BytesRead Output: actual bytes read
 * @return E_OK always
 */
Std_ReturnType Uart_Hw_ReadRx(uint8* Buffer, uint8 Length, uint8* BytesRead)
{
    uint8 n = 0u;

    if ((Buffer != NULL_PTR) && (BytesRead != NULL_PTR)) {
        while ((n < Length) && (uart_rx_pos < uart_rx_count)) {
            Buffer[n] = uart_rx[uart_rx_pos];
            n++;
            uart_rx_pos++;
        }
    }
    if (BytesRead != NULL_PTR) {
        *BytesRead = n;
    }
    return E_OK;
}

/**
 * @brief  Get UART status (POSIX: always idle)
 * @return UART_IDLE (1u)
 */
uint8 Uart_Hw_GetStatus(void)
{
    return 1u; /* UART_IDLE */
}
