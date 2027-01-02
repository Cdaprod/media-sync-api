from array import array
import sqlite3

from scripts.qualify_qdrant_restore import ids_digest
from scripts.reconcile_intelligence_restore import table_digest, vector_equal


def test_vector_comparison_normalizes_cosine_and_rejects_mismatch():
    vector = array("f", [3.0, 4.0]).tobytes()
    assert vector_equal(vector, [0.6, 0.8])
    assert not vector_equal(vector, [0.6])
    assert not vector_equal(vector, [0.6, 0.7])
    assert vector_equal(array("f", [0.0, 0.0]).tobytes(), [0.0, 0.0])


def test_table_digest_preserves_types_and_row_boundaries():
    with sqlite3.connect(":memory:") as db:
        db.execute("CREATE TABLE sample (value)")
        db.executemany("INSERT INTO sample VALUES (?)", [(1,), ("1",), (b"1",), (None,)])
        original = table_digest(db, "sample")
        assert original[0] == 4
        db.execute("UPDATE sample SET value='1' WHERE rowid=1")
        assert table_digest(db, "sample") != original


def test_id_digest_is_order_independent():
    assert ids_digest([1, "a", 2]) == ids_digest([2, 1, "a"])
    assert ids_digest([1]) != ids_digest(["1"])
