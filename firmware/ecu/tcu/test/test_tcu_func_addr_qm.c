/** @file test_tcu_func_addr_qm.c -- the generated PduR table of the TCU with the real PduR
 *  @verifies SWR-TCU-012 */
#include "unity.h"

#include "../cfg/PduR_Cfg_Tcu.c"
#include "../../../bsw/ecual/PduR/src/PduR.c"

static uint32    mock_cantp_calls;
static uint32    mock_com_calls;
static PduIdType mock_cantp_id;

void CanTp_RxIndication(PduIdType RxPduId, const PduInfoType* PduInfoPtr) { (void)PduInfoPtr; mock_cantp_id = RxPduId; mock_cantp_calls++; }
void Com_RxIndication(PduIdType RxPduId, const PduInfoType* PduInfoPtr) { (void)RxPduId; (void)PduInfoPtr; mock_com_calls++; }
void Dcm_RxIndication(PduIdType RxPduId, const PduInfoType* PduInfoPtr) { (void)RxPduId; (void)PduInfoPtr; }
void Xcp_RxIndication(PduIdType RxPduId, const PduInfoType* PduInfoPtr) { (void)RxPduId; (void)PduInfoPtr; }
Std_ReturnType CanIf_Transmit(PduIdType TxPduId, const PduInfoType* PduInfoPtr) { (void)TxPduId; (void)PduInfoPtr; return E_OK; }
Std_ReturnType CanIf_CancelTransmit(PduIdType TxPduId) { (void)TxPduId; return E_OK; }
void Det_ReportError(uint16 m, uint8 i, uint8 a, uint8 e) { (void)m; (void)i; (void)a; (void)e; }

void setUp(void)
{
    mock_cantp_calls = 0u;
    mock_com_calls = 0u;
    mock_cantp_id = 0u;
    PduR_Init(&tcu_pdur_config);
}

void tearDown(void) { }

static void receive(PduIdType id)
{
    uint8 frame[8] = { 0x02u, 0x10u, 0x01u, 0u, 0u, 0u, 0u, 0u };
    PduInfoType pdu = { frame, 8u };
    PduR_CanIfRxIndication(id, &pdu);
}

/** @verifies SWR-TCU-012 -- a functional request reaches ISO-TP with its own id, not Com */
void test_functional_request_reaches_cantp(void)
{
    receive(TCU_COM_RX_UDS_FUNC_REQUEST);
    TEST_ASSERT_EQUAL_UINT32(1u, mock_cantp_calls);
    TEST_ASSERT_EQUAL_UINT32(0u, mock_com_calls);
    TEST_ASSERT_EQUAL_UINT16(TCU_COM_RX_UDS_FUNC_REQUEST, mock_cantp_id);
}

/** @verifies SWR-TCU-012 -- the physical request keeps its route */
void test_physical_request_reaches_cantp(void)
{
    receive(TCU_COM_RX_UDS_PHYS_REQ_TCU);
    TEST_ASSERT_EQUAL_UINT32(1u, mock_cantp_calls);
    TEST_ASSERT_EQUAL_UINT16(TCU_COM_RX_UDS_PHYS_REQ_TCU, mock_cantp_id);
}

int main(void)
{
    UNITY_BEGIN();
    RUN_TEST(test_functional_request_reaches_cantp);
    RUN_TEST(test_physical_request_reaches_cantp);
    return UNITY_END();
}
