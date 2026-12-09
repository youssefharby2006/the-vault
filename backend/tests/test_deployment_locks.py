import pytest

from ingestion_pipeline.locks import document_lock


@pytest.mark.parametrize("key", ["https://example.com/a?b=c", "../outside", "a\\b", "a:b"])
def test_refresh_keys_stay_inside_the_shared_lock_directory(tmp_path, key):
    with document_lock(key, lock_dir=tmp_path):
        files = list(tmp_path.glob("*.lock"))
        assert len(files) == 1
        assert files[0].resolve().parent == tmp_path.resolve()
        assert files[0].name.isascii()
        assert ":" not in files[0].name
    assert not list(tmp_path.iterdir())
