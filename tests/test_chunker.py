import pytest

from ingestion_engine import DocumentChunk, TextChunker


def test_short_text_is_one_chunk():
    assert TextChunker(chunk_size=50, overlap=10).chunk("one two three") == ["one two three"]


def test_empty_text_gives_no_chunks():
    assert TextChunker().chunk("   \n\t ") == []


def test_windows_overlap_and_cover_every_word():
    words = [f"w{i}" for i in range(25)]
    chunks = TextChunker(chunk_size=10, overlap=3).chunk(" ".join(words))
    assert [len(c.split()) for c in chunks] == [10, 10, 10, 4]
    # consecutive windows share exactly `overlap` words
    assert chunks[0].split()[-3:] == chunks[1].split()[:3]
    seen = {w for c in chunks for w in c.split()}
    assert seen == set(words)


@pytest.mark.parametrize("size,overlap", [(10, 10), (10, 12)])
def test_overlap_must_be_smaller_than_chunk(size, overlap):
    with pytest.raises(ValueError):
        TextChunker(chunk_size=size, overlap=overlap)


def test_chunk_token_estimate_is_filled_in():
    chunk = DocumentChunk(source_file="x.txt", chunk_index=0, total_chunks=1, text="a b c d e f g h")
    assert chunk.token_estimate == 6
