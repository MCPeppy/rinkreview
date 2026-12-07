import struct

from rink.ingest.probe import _parse_hexdump, classify, parse_amf0_timestamps


def test_classify_by_resolution_not_name():
    assert classify(3840, 1536) == "pano"
    assert classify(1920, 1080) == "tracked"
    assert classify(1280, 720) is None


def test_amf0_number_and_json_payloads():
    ts = 1796597997602
    amf = b"\x02\x00\x0fonTimeCoordInfo\x03" + b"\x00\x09timestamp" + b"\x00" + struct.pack(">d", float(ts)) + b"\x00\x00\x09"
    assert parse_amf0_timestamps(amf) == [float(ts)]
    js = b'\x02\x00\x0fonTimeCoordInfo\x02\x00\x1d{"timestamp": 1796597997602}'
    assert parse_amf0_timestamps(js) == [float(ts)]
    amf_str = b"\x00\x09timestamp\x02\x00\x0d1796597997602"
    assert parse_amf0_timestamps(amf_str) == [float(ts)]


def test_hexdump_parse():
    text = ("00000000: 0200 0f6f 6e54 696d 6543 6f6f 7264 496e  ...onTimeCoordIn\n"
            "00000010: 666f                                     fo\n")
    assert _parse_hexdump(text) == b"\x02\x00\x0fonTimeCoordInfo"
