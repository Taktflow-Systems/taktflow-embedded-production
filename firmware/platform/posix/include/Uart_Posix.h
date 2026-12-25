/**
 * @file    Uart_Posix.h
 * @brief   Simulation side of the POSIX UART stand-in
 * @author  Taktflow
 * @date    2026-12-25
 */
#ifndef UART_POSIX_H
#define UART_POSIX_H

#include "Platform_Types.h"

/**
 * @brief  Put one TFMini-S frame with this distance into the receive buffer
 * @param  DistanceCm  Distance of the simulated sensor; 0 means no sensor frame, nothing is received
 * @return None
 * @note   Called from the scheduler context only; an unread frame is replaced by the newer one.
 */
void Uart_Posix_SetLidarDistance(uint16 DistanceCm);

#endif /* UART_POSIX_H */
