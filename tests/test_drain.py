import pytest

from logclust.drain import WILDCARD, Drain, is_param, mask, tokenize


@pytest.mark.parametrize("raw,expected", [
    ("Payment 3f2a1b9c-1d2e-4f5a-8b9c-0d1e2f3a4b5c captured", "Payment <UUID> captured"),
    ("from 10.0.0.12 port", "from <IP> port"),
    ("connect db:5432", "connect db:<NUM>"),
    ("device a1b2c3d4e5f60718 ok", "device <HEX> ok"),
    ("addr 0xdeadbeef", "addr <HEX>"),
    ("took 125ms", "took <NUM>ms"),
    ("amount 12.50 EUR", "amount <NUM> EUR"),
    ("acct-4821", "acct-<NUM>"),
    ("api v1 stays", "api v1 stays"),
])
def test_mask(raw, expected):
    assert mask(raw) == expected


def test_mask_ip_with_port():
    assert mask("to 10.1.2.3:8080 now") == "to <IP> now"


def test_tokenize_splits_paths_and_kv():
    assert tokenize("GET /api/v1/items?page=<NUM>") == ["GET", "api", "v1", "items", "page", "<NUM>"]


def test_is_param():
    assert is_param("<NUM>") and is_param(WILDCARD) and is_param("abc123")
    assert not is_param("orders")


def test_same_template_merges_and_wildcards():
    d = Drain()
    a = d.add("Email queued for user 5 template welcome")
    b = d.add("Email queued for user 7 template invoice")
    assert a.cluster_id == b.cluster_id
    assert b.template == "Email queued for user <NUM> template <*>"
    assert b.size == 2


def test_different_lengths_never_merge():
    d = Drain()
    assert d.add("Job 1 failed").cluster_id != d.add("Job 1 failed badly").cluster_id


def test_different_prefix_routes_separately():
    d = Drain()
    a = d.add("Retrying charge for invoice 1 attempt 2")
    b = d.add("Connection pool exhausted active 5 max 64")
    assert a.cluster_id != b.cluster_id


def test_low_similarity_creates_new_cluster():
    d = Drain(sim_threshold=0.9)
    a = d.add("alpha beta gamma delta")
    b = d.add("alpha beta zeta theta")
    assert a.cluster_id != b.cluster_id


def test_known_failure_mode_single_token_difference_merges():
    # Drain merges messages that differ in one constant word - documented limitation
    d = Drain(sim_threshold=0.6)
    a = d.add("Subscription 1 renewed for plan team")
    b = d.add("Subscription 2 cancelled for plan team")
    assert a.cluster_id == b.cluster_id


def test_high_threshold_separates_single_word_difference():
    d = Drain(sim_threshold=0.9)
    a = d.add("Subscription 1 renewed for plan team")
    b = d.add("Subscription 2 cancelled for plan team")
    assert a.cluster_id != b.cluster_id


def test_match_does_not_mutate():
    d = Drain()
    d.add("User 1 logged in")
    before = {k: (v.size, list(v.tokens)) for k, v in d.clusters.items()}
    m = d.match("User 99 logged in")
    assert m is not None
    assert {k: (v.size, list(v.tokens)) for k, v in d.clusters.items()} == before


def test_match_unknown_returns_none():
    d = Drain()
    d.add("hello world")
    assert d.match("completely different message here") is None


def test_service_counts_and_sample():
    d = Drain()
    c = d.add("Job 1 failed", "worker")
    d.add("Job 2 failed", "worker")
    d.add("Job 3 failed", "other")
    assert c.services == {"worker": 2, "other": 1}
    assert c.sample == "Job 1 failed"


def test_templates_sorted_by_size():
    d = Drain()
    for i in range(3):
        d.add(f"a b {i}")
    d.add("x y z w")
    sizes = [c.size for c in d.templates()]
    assert sizes == sorted(sizes, reverse=True)


def test_max_children_overflow_goes_to_wildcard():
    d = Drain(depth=3, max_children=2)
    for w in ["aa", "bb", "cc", "dd"]:
        d.add(f"{w} constant tail")
    root_len = d.root.children[3]
    assert len(root_len.children) <= 3 and WILDCARD in root_len.children


def test_without_masking_numbers_still_wildcarded():
    d = Drain(use_masking=False)
    d.add("Job 12 done in 3 s")
    c = d.add("Job 99 done in 4 s")
    assert c.template == "Job <*> done in <*> s"


@pytest.mark.parametrize("kwargs", [{"depth": 2}, {"sim_threshold": 0}, {"sim_threshold": 1.5}])
def test_invalid_params(kwargs):
    with pytest.raises(ValueError):
        Drain(**kwargs)


def test_similarity_function():
    assert Drain.similarity(["a", "b", WILDCARD], ["a", "x", "y"]) == (1 / 3, 1)
    assert Drain.similarity(["a"], ["a", "b"]) == (0.0, 0)


def test_full_wildcard_match_fallback():
    d = Drain(sim_threshold=0.9)
    a = d.add("x 1 y")
    d.clusters[a.cluster_id].tokens = ["x", WILDCARD, WILDCARD]
    assert d.add("x 2 z").cluster_id == a.cluster_id


def test_deterministic_ids():
    msgs = [f"Payment {i} captured in {i * 3}ms" for i in range(20)] + ["other msg"]
    ids1 = [Drain().add(m).cluster_id for m in msgs]
    d1, d2 = Drain(), Drain()
    assert [d1.add(m).cluster_id for m in msgs] == [d2.add(m).cluster_id for m in msgs]
    assert len(set(ids1)) == 1
