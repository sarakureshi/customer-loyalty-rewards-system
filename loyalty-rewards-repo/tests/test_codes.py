from app import codes


def test_generated_codes_are_well_formed_and_unique():
    seen = {codes.generate_code() for _ in range(2000)}
    assert len(seen) == 2000
    assert all(len(c) == 12 and codes.is_well_formed(c) for c in seen)


def test_alphabet_has_no_lookalikes():
    assert not set("01OIL") & set(codes.ALPHABET)


def test_normalise_accepts_dashes_spaces_and_lowercase():
    c = codes.generate_code()
    assert codes.is_well_formed(codes.pretty(c).lower())
    assert codes.is_well_formed(" " + codes.pretty(c).replace("-", " ") + " ")


def test_single_character_typo_is_detected():
    c = codes.generate_code()
    for i in range(12):
        bad_char = next(ch for ch in codes.ALPHABET if ch != c[i])
        bad = c[:i] + bad_char + c[i + 1:]
        assert not codes.is_well_formed(bad), f"typo at {i} not caught"


def test_garbage_is_rejected():
    for junk in ["", None, "123", "A" * 40, "0000-0000-0000", "!!!!"]:
        assert not codes.is_well_formed(junk)


def test_hash_depends_on_secret_and_ignores_formatting():
    c = codes.generate_code()
    assert codes.hash_code(c, "s1") != codes.hash_code(c, "s2")
    assert codes.hash_code(c, "s1") == codes.hash_code(codes.pretty(c).lower(), "s1")
    assert c not in codes.hash_code(c, "s1")
