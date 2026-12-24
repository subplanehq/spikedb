"""An image library: look for similar pictures and copies, by picture or by caption."""

import numpy as np
import pyarrow as pa
import pytest
from corpus import nearest, recall

IMAGES, DIM = 20_000, 64


@pytest.fixture(scope="module")
def pictures():
    rng = np.random.default_rng(4)
    subjects = rng.normal(size=(100, DIM))
    vectors = (subjects[rng.integers(0, 100, IMAGES)] + 0.5 * rng.normal(size=(IMAGES, DIM))).astype("float32")
    vectors[IMAGES // 2 + 1] = vectors[17]  # the same picture uploaded twice
    return vectors


def fill(engine, db, vectors, name="images"):
    column = pa.FixedSizeListArray.from_arrays(pa.array(vectors.ravel()), vectors.shape[1])
    table = db.create_table(name, data=pa.table({"id": np.arange(len(vectors)), "vector": column}))
    if engine == "arterydb":
        table.create_index(metric="cosine")
    else:
        table.create_index(metric="cosine", index_type="IVF_HNSW_SQ", num_partitions=1, vector_column_name="vector")
    return table


@pytest.fixture(scope="module")
def table(engine, shared_db, pictures):
    return fill(engine, shared_db, pictures)


def test_pictures_like_an_upload(table, pictures, timed):
    uploads = pictures[:40] + 0.2 * np.random.default_rng(5).normal(size=(40, DIM)).astype("float32")
    found = []
    for upload in uploads:
        with timed("images: similar pictures"):
            found.append([row["id"] for row in table.search(upload).metric("cosine").limit(10).to_list()])
    assert recall(found, [nearest(pictures, upload, 10) for upload in uploads]) >= 0.9


def test_a_picture_uploaded_twice(table, pictures):
    rows = table.search(pictures[17]).metric("cosine").limit(2).to_list()
    assert {row["id"] for row in rows} == {17, IMAGES // 2 + 1}
    assert all(row["_distance"] < 0.01 for row in rows)


def caption_recall(vectors, search):
    """How many of the 10 nearest pictures 30 captions find. Captions lie far from every picture, as with CLIP."""
    found, exact = [], []
    for caption in np.random.default_rng(6).normal(size=(30, DIM)).astype("float32"):
        rows = search(caption).metric("cosine").limit(10).to_list()
        last = vectors[nearest(vectors, caption, 10)[-1]]
        farthest = 1 - last @ caption / np.linalg.norm(last) / np.linalg.norm(caption)
        # Copies of a picture are equally near, so any of them is right.
        found.append([i for i, row in enumerate(rows) if row["_distance"] <= farthest + 0.002])
        exact.append(list(range(10)))
    return recall(found, exact)


@pytest.mark.gap(
    "the default ef of 64 finds fewer than 9 in 10 of the nearest rows when queries lie far from the data",
    raises=AssertionError,
)
def test_a_caption_finds_pictures(table, pictures):
    assert caption_recall(pictures, table.search) >= 0.9


def test_a_caption_finds_pictures_in_a_space_with_a_gap(engine, db):
    """In CLIP's space pictures point one way and captions another, so every picture is about as far from a caption."""
    rng = np.random.default_rng(8)
    subjects, looks, words = rng.normal(size=(200, 24)), rng.normal(size=(24, 512)), rng.normal(size=(2, 512))
    pictures = (subjects[rng.integers(0, 200, 10_000)] + rng.normal(size=(10_000, 24))) @ looks + 5 * words[0]
    captions = 0.2 * (pictures[:30] - 5 * words[0]) + rng.normal(size=(30, 512)) + 5 * words[1]
    pictures, captions = pictures.astype("float32"), captions.astype("float32")
    table = fill(engine, db, pictures)
    found = [[row["id"] for row in table.search(c).metric("cosine").limit(10).to_list()] for c in captions]
    assert recall(found, [nearest(pictures, c, 10) for c in captions]) >= 0.9


def test_a_caption_finds_pictures_among_placeholders(engine, db, pictures):
    """Two fifths of the library show the same "no image yet" picture."""
    vectors = pictures.copy()
    rng = np.random.default_rng(1)
    vectors[rng.permutation(IMAGES)[: IMAGES * 2 // 5]] = rng.normal(size=DIM)
    table = fill(engine, db, vectors)
    assert caption_recall(vectors, lambda caption: table.search(caption).ef(256)) >= 0.9


def test_a_picture_and_its_caption_each_have_a_vector(db):
    rows = [{"id": i, "picture": [float(i), 0.0], "caption": [0.0, float(-i), 1.0]} for i in range(6)]
    vector = lambda dim: pa.list_(pa.float32(), dim)
    schema = pa.schema([("id", pa.int64()), ("picture", vector(2)), ("caption", vector(3))])
    table = db.create_table("images", data=rows, schema=schema)
    by_picture = table.search([5.0, 0.0], vector_column_name="picture").limit(1).to_list()
    by_caption = table.search([0.0, 0.0, 1.0], vector_column_name="caption").limit(1).to_list()
    assert (by_picture[0]["id"], by_caption[0]["id"]) == (5, 0)


@pytest.mark.gap("bytes cannot be stored")
def test_thumbnails_kept_beside_the_vectors(db):
    table = db.create_table("images", data=[{"id": 1, "thumbnail": b"\x89PNG\x00", "vector": [1.0, 2.0]}])
    assert table.search([1.0, 2.0]).to_list()[0]["thumbnail"] == b"\x89PNG\x00"


@pytest.mark.gap("there is no hamming distance")
def test_perceptual_hashes(db):
    hashes = pa.array([[0, 0], [255, 0], [1, 0]], pa.list_(pa.uint8(), 2))
    table = db.create_table("images", data=pa.table({"id": [0, 1, 2], "vector": hashes}))
    assert [row["id"] for row in table.search([0, 0]).metric("hamming").limit(2).to_list()] == [0, 2]
