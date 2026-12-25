"""Tests for gen_signal_tests.py: its output must keep what the committed test file holds."""

import importlib.util
import re
from pathlib import Path

import pytest

GENERATOR = Path(__file__).resolve().parents[1] / "gen_signal_tests.py"


@pytest.fixture(scope="module")
def generated(tmp_path_factory):
    spec = importlib.util.spec_from_file_location("gen_signal_tests", GENERATOR)
    gen = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gen)
    committed = gen.OUT_C.read_text(encoding="utf-8")
    out = tmp_path_factory.mktemp("gen")
    gen.OUT_C, gen.OUT_SH = out / "signals.c", out / "runner.sh"
    gen.main()
    return gen.OUT_C.read_text(encoding="utf-8"), committed


def functions(text):
    return dict(re.findall(r"^void (\w+)\(void\)\n(\{\n.*?\n\})$", text, re.M | re.S))


def test_set_up_receives_frames_without_an_e2e_header(generated):
    text, _ = generated
    set_up = text[text.index("void setUp(void)"):text.index("void tearDown(void)")]
    assert "rx_pdus[i].E2eProtected = FALSE;" in set_up
    assert "Com_Init(&pack_config);" in set_up
    assert "Com_Init(&cvc_com_config);" not in set_up


def test_signed_16_bit_maximum_is_expected_as_minus_one(generated):
    text, _ = generated
    assert "TEST_ASSERT_EQUAL_INT16(-1, result);  /* 0xFFFF as sint16 = -1 */" in text
    assert "TEST_ASSERT_EQUAL_INT16(65535, result);" not in text


def test_preamble_is_the_committed_one(generated):
    text, committed = generated
    end = "void tearDown(void)"
    assert text[:text.index(end)] == committed[:committed.index(end)]


def test_every_committed_test_is_generated_unchanged(generated):
    text, committed = generated
    new, old = functions(text), functions(committed)
    assert len(old) > 200
    assert [name for name, body in old.items() if new.get(name) != body] == []
