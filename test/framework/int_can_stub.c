/**
 * @file    int_can_stub.c
 * @brief   What the integration tests do not test: rest of the CAN driver, and the upper layers beside Com
 *
 * @details The weak functions give way to the real CanTp and to the pin mock of a test.
 */
#include "Can.h"
#include "CanTp.h"
#include "Dio.h"
#include "Xcp.h"

Std_ReturnType Can_SetControllerMode(uint8 Controller, Can_StateType Mode)
{
    (void)Controller;
    (void)Mode;
    return E_OK;
}

boolean Can_CancelPending(Can_IdType CanId)
{
    (void)CanId;
    return FALSE;
}

void Xcp_RxIndication(PduIdType RxPduId, const PduInfoType* PduInfoPtr)
{
    (void)RxPduId;
    (void)PduInfoPtr;
}

__attribute__((weak)) void CanTp_RxIndication(PduIdType RxPduId, const PduInfoType* PduInfoPtr)
{
    (void)RxPduId;
    (void)PduInfoPtr;
}

/** The watchdog manager toggles the pin of the external watchdog */
__attribute__((weak)) uint8 Dio_FlipChannel(uint8 ChannelId)
{
    (void)ChannelId;
    return 0u;
}
