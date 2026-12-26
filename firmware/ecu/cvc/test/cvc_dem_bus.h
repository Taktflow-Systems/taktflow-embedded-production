/** @file cvc_dem_bus.h -- the real Dem.c with a recording bus: which trouble codes go out on 0x500 */
#ifndef CVC_DEM_BUS_H
#define CVC_DEM_BUS_H

#include "../../../bsw/services/Dem/src/Dem.c"

static uint32 bus_codes[64];
static uint8  bus_count;

Std_ReturnType PduR_Transmit(PduIdType TxPduId, const PduInfoType* PduInfoPtr)
{
    const uint8* d = PduInfoPtr->SduDataPtr;
    (void)TxPduId;
    if (bus_count < 64u) {
        bus_codes[bus_count] = ((uint32)d[0] << 16u) | ((uint32)d[1] << 8u) | (uint32)d[2];
        bus_count++;
    }
    return E_OK;
}

void SchM_Enter_Exclusive(void) {}
void SchM_Exit_Exclusive(void) {}
Std_ReturnType NvM_ReadBlock(NvM_BlockIdType BlockId, void* NvM_DstPtr) { (void)BlockId; (void)NvM_DstPtr; return E_OK; }
Std_ReturnType NvM_WriteBlock(NvM_BlockIdType BlockId, const void* NvM_SrcPtr) { (void)BlockId; (void)NvM_SrcPtr; return E_OK; }
void Det_ReportError(uint16 m, uint8 i, uint8 a, uint8 e) { (void)m; (void)i; (void)a; (void)e; }
void Det_ReportRuntimeError(uint16 m, uint8 i, uint8 a, uint8 e) { (void)m; (void)i; (void)a; (void)e; }

static void __attribute__((unused)) bus_init(void)
{
    bus_count = 0u;
    Dem_Init(NULL_PTR);
    Dem_SetBroadcastPduId(1u);
}

/* TRUE if the next Dem cycle or an earlier one put the code on the bus */
static uint8 bus_has(uint32 code)
{
    uint8 i;
    Dem_MainFunction();
    for (i = 0u; i < bus_count; i++) {
        if (bus_codes[i] == code) {
            return TRUE;
        }
    }
    return FALSE;
}

#endif /* CVC_DEM_BUS_H */
