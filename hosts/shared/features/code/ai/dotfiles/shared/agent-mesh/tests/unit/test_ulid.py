import pytest

from agent_mesh import ulid
from agent_mesh.ulid import MonotonicUlid


def test_encode_decode_roundtrip():
    for value in (0, 1, 31, 32, 2**80, 2**127 + 12345, 2**128 - 1):
        text = ulid.encode(value)
        assert len(text) == 26
        assert ulid.decode(text) == value


def test_known_value():
    assert ulid.decode("0000000000000000000000000Z") == 31
    assert ulid.encode(0) == "0" * 26
    assert ulid.encode(2**128 - 1) == "7" + "Z" * 25


def test_encode_sorts_like_integers():
    values = [0, 5, 31, 32, 2**40, 2**80, 2**128 - 1]
    assert [ulid.encode(v) for v in values] == sorted(ulid.encode(v) for v in values)


@pytest.mark.parametrize("text", ["", "short", "8" + "0" * 25, "I" + "0" * 25, "0" * 25 + "u", "../x"])
def test_decode_rejects(text):
    with pytest.raises(ValueError):
        ulid.decode(text)


def test_encode_rejects_out_of_range():
    with pytest.raises(ValueError):
        ulid.encode(2**128)
    with pytest.raises(ValueError):
        ulid.encode(-1)


def test_timestamp_ms():
    generator = MonotonicUlid(clock_ms=lambda: 1795711579386, random_bits=lambda: 7)
    assert ulid.timestamp_ms(generator.next()) == 1795711579386


def test_strictly_increasing_within_one_millisecond():
    # A random source that always returns 0 forces a collision every call.
    generator = MonotonicUlid(clock_ms=lambda: 1000, random_bits=lambda: 0)
    ids = [generator.next() for _ in range(50)]
    assert ids == sorted(set(ids))


def test_strictly_increasing_when_clock_goes_back():
    times = iter([2000, 1000, 1000, 500])
    generator = MonotonicUlid(clock_ms=lambda: next(times), random_bits=lambda: 0)
    ids = [generator.next() for _ in range(4)]
    assert ids == sorted(set(ids))


def test_real_clock_is_increasing():
    generator = MonotonicUlid()
    ids = [generator.next() for _ in range(1000)]
    assert ids == sorted(set(ids))


def test_next_exceeds_floor_in_the_future():
    generator = MonotonicUlid(clock_ms=lambda: 1000, random_bits=lambda: 0)
    floor = ulid.encode((9000 << 80) | 5)
    first = generator.next(floor)
    assert first > floor
    assert generator.next() > first


def test_next_exceeds_floor_equal_to_candidate():
    generator = MonotonicUlid(clock_ms=lambda: 1000, random_bits=lambda: 3)
    floor = ulid.encode((1000 << 80) | 3)
    assert generator.next(floor) > floor


def test_floor_below_candidate_does_not_force_increment():
    generator = MonotonicUlid(clock_ms=lambda: 1000, random_bits=lambda: 3)
    assert generator.next(ulid.encode(1)) == ulid.encode((1000 << 80) | 3)


def test_floor_must_be_a_ulid():
    with pytest.raises(ValueError):
        MonotonicUlid().next("../x")


def test_overflow():
    generator = MonotonicUlid(clock_ms=lambda: 0, random_bits=lambda: 0)
    with pytest.raises(OverflowError):
        generator.next(ulid.encode(2**128 - 1))
