/**
 * @file    test_NvM_asilb.c
 * @brief   Unit tests for the file-backed NvM of the POSIX build
 * @date    2026-12-26
 *
 * @verifies SWR-BSW-020, SWR-BSW-031
 *
 * Linux only: the test replaces fsync() of the C library to see whether a write waits for the disk.
 */
#include <unistd.h>

#include "unity.h"
#include "NvM.h"

#define TEST_BLOCK       65001u
#define TEST_BLOCK_FILE  "/tmp/nvm_block_65001.bin"

static uint32 sync_calls;
static uint8  det_errors;

int fsync(int fd)
{
    (void)fd;
    sync_calls++;
    return 0;
}

void Det_ReportError(uint16 ModuleId, uint8 InstanceId, uint8 ApiId, uint8 ErrorId)
{
    (void)ModuleId;
    (void)InstanceId;
    (void)ApiId;
    (void)ErrorId;
    det_errors++;
}

void setUp(void)
{
    sync_calls = 0u;
    det_errors = 0u;
    (void)unlink(TEST_BLOCK_FILE);
}

void tearDown(void)
{
    (void)unlink(TEST_BLOCK_FILE);
}

/** @verifies SWR-BSW-020 */
void test_NvM_a_written_block_is_read_back(void)
{
    static uint8 out[NVM_BLOCK_SIZE];
    static uint8 in[NVM_BLOCK_SIZE];
    uint16 i;

    for (i = 0u; i < NVM_BLOCK_SIZE; i++) {
        out[i] = (uint8)(i * 7u);
    }
    TEST_ASSERT_EQUAL(E_OK, NvM_WriteBlock(TEST_BLOCK, out));
    TEST_ASSERT_EQUAL(E_OK, NvM_ReadBlock(TEST_BLOCK, in));
    TEST_ASSERT_EQUAL_MEMORY(out, in, NVM_BLOCK_SIZE);
}

/** @verifies SWR-BSW-031: the caller is the main loop of an ECU, a wait for the disk stops its heartbeat */
void test_NvM_a_write_does_not_wait_for_the_disk(void)
{
    static const uint8 out[NVM_BLOCK_SIZE] = {1u};

    TEST_ASSERT_EQUAL(E_OK, NvM_WriteBlock(TEST_BLOCK, out));
    TEST_ASSERT_EQUAL_UINT32(0u, sync_calls);
}

/** @verifies SWR-BSW-020 */
void test_NvM_a_block_that_was_never_written_leaves_the_ram_mirror(void)
{
    static uint8 in[NVM_BLOCK_SIZE] = {0xA5u};

    TEST_ASSERT_EQUAL(E_OK, NvM_ReadBlock(TEST_BLOCK, in));
    TEST_ASSERT_EQUAL_HEX8(0xA5u, in[0]);
}

/** @verifies SWR-BSW-031 */
void test_NvM_null_pointers_are_refused(void)
{
    TEST_ASSERT_EQUAL(E_NOT_OK, NvM_ReadBlock(TEST_BLOCK, NULL_PTR));
    TEST_ASSERT_EQUAL(E_NOT_OK, NvM_WriteBlock(TEST_BLOCK, NULL_PTR));
    TEST_ASSERT_EQUAL_UINT8(2u, det_errors);
}

int main(void)
{
    UNITY_BEGIN();
    RUN_TEST(test_NvM_a_written_block_is_read_back);
    RUN_TEST(test_NvM_a_write_does_not_wait_for_the_disk);
    RUN_TEST(test_NvM_a_block_that_was_never_written_leaves_the_ram_mirror);
    RUN_TEST(test_NvM_null_pointers_are_refused);
    return UNITY_END();
}
