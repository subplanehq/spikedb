"""A shop's catalog: search by meaning and by words, under price, stock and category filters, with paging."""

import numpy as np
import pyarrow as pa
import pytest
from corpus import nearest, recall

PRODUCTS = 20_000
DIM = 96
CATEGORIES = ("shoes", "coats", "lamps", "chairs", "mugs", "bags")
BRANDS = ("Nørd", "Acme", "O'Hara", "Zeta", "acme")
COLORS = ("red", "blue", "green", "black")


@pytest.fixture(scope="module")
def catalog():
    rng = np.random.default_rng(1)
    category = rng.integers(0, len(CATEGORIES), PRODUCTS)
    brand, color = rng.integers(0, len(BRANDS), PRODUCTS), rng.integers(0, len(COLORS), PRODUCTS)
    # Products look like others of their category, brand and color.
    parts = [rng.normal(size=(len(names), DIM)) for names in (CATEGORIES, BRANDS, COLORS)]
    vectors = sum(p[i] for p, i in zip(parts, (category, brand, color))) + 0.8 * rng.normal(size=(PRODUCTS, DIM))
    price = np.round(rng.lognormal(3.5, 0.8, PRODUCTS), 2)
    stock = [None if x < 0.05 else int(x * 40) for x in rng.random(PRODUCTS)]
    return {
        "sku": np.arange(PRODUCTS),
        "title": [
            f"{BRANDS[b]} {COLORS[c]} {CATEGORIES[k]} no{i}" for i, (b, c, k) in enumerate(zip(brand, color, category))
        ],
        "brand": np.array(BRANDS)[brand],
        "category": np.array(CATEGORIES)[category],
        "price": price,
        "list_price": np.round(price * rng.choice([1.0, 1.25], PRODUCTS), 2),
        "stock": np.array(stock, dtype=object),
        "vector": vectors.astype("float32"),
    }


def arrow(catalog, rows=slice(None)):
    columns = {name: pa.array(values[rows]) for name, values in catalog.items() if name not in ("vector", "title")}
    columns["title"] = pa.array(catalog["title"][rows])
    columns["vector"] = pa.FixedSizeListArray.from_arrays(pa.array(catalog["vector"][rows].ravel()), DIM)
    return pa.table(columns)


@pytest.fixture(scope="module")
def table(engine, shared_db, catalog):
    table = shared_db.create_table("products", data=arrow(catalog))
    table.create_fts_index("title")
    if engine == "arterydb":
        table.create_index(metric="cosine")
    else:
        table.create_index(metric="cosine", index_type="IVF_HNSW_SQ", num_partitions=1, vector_column_name="vector")
    return table


@pytest.fixture
def small(db, catalog):
    return db.create_table("products", data=arrow(catalog, slice(500)))


SHELVES = {
    "category = 'shoes'": lambda c: c["category"] == "shoes",
    "category = 'shoes' AND price BETWEEN 20 AND 40": lambda c: (
        (c["category"] == "shoes") & (c["price"] >= 20) & (c["price"] <= 40)
    ),
    "category IN ('mugs', 'bags') AND price < 15.5": lambda c: (
        np.isin(c["category"], ["mugs", "bags"]) & (c["price"] < 15.5)
    ),
    "stock > 0 AND NOT (brand = 'O''Hara' OR price >= 100)": lambda c: (
        np.array([s is not None and s > 0 for s in c["stock"]]) & (c["brand"] != "O'Hara") & (c["price"] < 100)
    ),
    "stock IS NULL AND title LIKE '%blue lamps%'": lambda c: np.array(
        [s is None and "blue lamps" in t for s, t in zip(c["stock"], c["title"])]
    ),
    "price > 1000000": lambda c: c["price"] > 1e6,
}


@pytest.mark.parametrize("where", SHELVES)
def test_a_filtered_shelf_holds_the_right_products(table, catalog, where, timed):
    allowed = SHELVES[where](catalog)
    assert table.count_rows(where) == allowed.sum()
    queries = catalog["vector"][100:115] + 0.3
    found, exact = [], []
    for query in queries:
        with timed("shop: filtered vector search"):
            rows = table.search(query).metric("cosine").where(where).limit(24).to_list()
        found.append([row["sku"] for row in rows])
        exact.append(nearest(catalog["vector"], query, 24, allowed=allowed))
        assert allowed[found[-1]].all() and len(rows) == min(24, allowed.sum())
    assert not allowed.any() or recall(found, exact) >= 0.9


def test_similar_products(table, catalog, timed):
    queries = range(0, 2000, 40)
    found = []
    for sku in queries:
        with timed("shop: similar products"):
            rows = table.search(catalog["vector"][sku]).metric("cosine").where(f"sku != {sku}").limit(10).to_list()
        found.append([row["sku"] for row in rows])
    exact = [nearest(catalog["vector"], catalog["vector"][s], 10, allowed=catalog["sku"] != s) for s in queries]
    assert recall(found, exact) >= 0.9


def test_words_and_filters_together(table, catalog, timed):
    with timed("shop: text search with filter"):
        rows = table.search("red lamps", query_type="fts").where("price < 30").limit(PRODUCTS).to_list()
    either = [
        i
        for i, t in enumerate(catalog["title"])
        if ("red" in t.split() or "lamps" in t.split()) and catalog["price"][i] < 30
    ]
    assert sorted(row["sku"] for row in rows) == either
    assert all({"red", "lamps"} <= set(row["title"].split()) for row in rows[:20])
    exact = table.search("no1234", query_type="fts").limit(3).to_list()
    assert [row["sku"] for row in exact] == [1234]


def test_hybrid_search_under_a_filter(table, catalog, timed):
    query = catalog["vector"][7]
    for _ in range(20):
        with timed("shop: hybrid search with filter"):
            rows = (
                table.search(query_type="hybrid")
                .vector(query)
                .text("green chairs")
                .where("price < 50")
                .limit(10)
                .to_list()
            )
    assert len(rows) == 10 and all(row["price"] < 50 for row in rows)
    assert len({row["sku"] for row in rows}) == 10


def test_pages_neither_repeat_nor_skip(table, catalog):
    query = catalog["vector"][3]
    search = lambda: table.search(query).metric("cosine").where("category = 'mugs'")
    pages = [[r["sku"] for r in search().limit(10).offset(10 * page).to_list()] for page in range(5)]
    together = [sku for page in pages for sku in page]
    assert len(set(together)) == 50
    exact = nearest(catalog["vector"], query, 50, allowed=catalog["category"] == "mugs")
    assert recall([together], [exact]) >= 0.9


def test_counts_beside_each_filter(table, catalog):
    counts = {c: table.count_rows(f"category = '{c}' AND stock > 0") for c in CATEGORIES}
    in_stock = np.array([s is not None and s > 0 for s in catalog["stock"]])
    assert counts == {c: ((catalog["category"] == c) & in_stock).sum() for c in CATEGORIES}


def test_a_nightly_feed_loaded_in_parts(db, catalog):
    table = db.create_table("products", data=arrow(catalog, slice(0, 1000)))
    for start in range(1000, 5000, 1000):
        table.add(arrow(catalog, slice(start, start + 1000)))
        table.delete(f"sku < {start - 500}")
        table.optimize()
    assert sorted(r["sku"] for r in table.search().select(["sku"]).to_list()) == list(range(3500, 5000))
    assert table.search(catalog["vector"][4321]).limit(1).to_list()[0]["sku"] == 4321


@pytest.mark.gap("update does not exist")
def test_a_price_change(small):
    small.update(where="sku = 3", values={"price": 9.99})
    assert [row["price"] for row in small.search().where("sku = 3").to_list()] == [9.99]


@pytest.mark.gap("merge_insert does not exist")
def test_a_feed_that_updates_and_adds(small, catalog):
    feed = arrow(catalog, slice(490, 510))
    small.merge_insert("sku").when_matched_update_all().when_not_matched_insert_all().execute(feed)
    assert small.count_rows() == 510


@pytest.mark.gap("filters cannot compare two columns")
def test_products_on_sale(small, catalog):
    assert small.count_rows("price < list_price") == (catalog["price"][:500] < catalog["list_price"][:500]).sum()


@pytest.mark.gap("filters have no functions")
def test_a_brand_in_any_case(small, catalog):
    assert small.count_rows("lower(brand) = 'acme'") == sum(b.lower() == "acme" for b in catalog["brand"][:500])


@pytest.mark.gap("filters have no arithmetic")
def test_a_discount_of_a_fifth(small):
    assert small.count_rows("price * 1.2 <= list_price") > 0


@pytest.mark.gap("columns cannot be added")
def test_a_new_column_for_every_product(small):
    small.add_columns({"rating": "cast(0 as float)"})
    assert small.schema.names[-1] == "rating"


@pytest.mark.gap("there are no versions to go back to")
def test_undoing_a_bad_import(small):
    before = small.version
    small.delete("true")
    small.restore(before)
    assert small.count_rows() == 500


@pytest.mark.gap("create_scalar_index does not exist")
def test_code_that_makes_its_indexes_the_lancedb_way(small):
    small.create_scalar_index("category")
    small.create_fts_index("title", use_tantivy=False, with_position=True)
    assert len(small.list_indices()) == 2
