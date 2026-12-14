from evals.metrics import content_words, duplicate_count, is_grounded, percentile, support

SRC = "TCP performs a three-way handshake with SYN, SYN-ACK and ACK segments before data is sent."


def test_content_words_drop_stopwords_and_fold_plurals():
    assert content_words("The segments are sent") == ["segment", "sent"]


def test_support_and_grounding():
    assert support("A three-way handshake with SYN and ACK", SRC) == 1.0
    assert support("A three-way handshake using SYN", SRC) == 0.8  # "using" is not in the source
    assert support("", SRC) == 0.0
    assert is_grounded("Three-way handshake", SRC)
    assert not is_grounded("Quantum entanglement of photons", SRC)


def test_duplicates_ignore_case_and_stopwords():
    qs = ["What is the handshake?", "what is a handshake", "Why is UDP used?"]
    assert duplicate_count(qs) == 1


def test_percentile_nearest_rank():
    vals = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10]
    assert percentile(vals, 50) == 5
    assert percentile(vals, 95) == 10
    assert percentile([], 95) == 0.0
