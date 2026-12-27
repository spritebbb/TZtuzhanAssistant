"""F11. A persona reset never implicitly authorizes deleting machine-wide files."""
import pytest

from backend.api.user_reset import api_user_reset
from backend.core import persona_profiles as profiles
from backend.core.config import config
from backend.core.userdb import db
from backend.storage.db_gateway import gateway


@pytest.mark.asyncio
async def test_persona_deep_reset_keeps_foreign_profiles_shared_manifests_and_files(isolated_data_dir):
    owner, other = profiles.active_id(), "synthetic-other"
    uid = profiles.active_user_id()
    db.ensure_user(uid)
    db.ensure_user(profiles.scoped_user_id(profile_id=other))
    files = [config.data_dir / d / "fixture" for d in ("chroma_mem0", "backups", "tts_cache")]
    for path in files:
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_bytes(b"synthetic")
    with gateway.transaction() as conn:
        for i in (1, 2, 3, 4):
            conn.execute("INSERT INTO voice_manifests(id,path,created_at) VALUES(?,?,'synthetic')",
                         (i, str(i)))
        conn.executemany("INSERT INTO voice_profiles(persona_id,reference_manifest_id,"
                         "provider_version,created_at) VALUES(?,?,'test','synthetic')",
                         [(owner, 1), (owner, 2), (other, 2), (other, 3)])

    refused = await api_user_reset(clear_shared=True)
    assert refused.status_code == 400
    assert db.get_user(uid)
    normal = await api_user_reset()
    assert normal["ok"]
    assert db.conn.execute("SELECT count(*) FROM voice_profiles").fetchone()[0] == 4
    assert all(p.is_file() for p in files)
    deep = await api_user_reset(deep=True)
    assert deep["ok"]
    result = deep["reset"]
    assert result["voice_profiles"] == 2 and result["voice_manifests"] == 1
    assert all(result["cleanup"][key] == "retained" for key in ("backups", "tts_cache", "mem0"))
    db.close()
    assert all(p.read_bytes() == b"synthetic" for p in files)
    assert [r[0] for r in db.conn.execute("SELECT persona_id FROM voice_profiles")] == [other, other]
    assert {r[0] for r in db.conn.execute("SELECT id FROM voice_manifests")} == {2, 3, 4}
    opted_in = await api_user_reset(deep=True, clear_shared=True)
    assert opted_in["ok"]
    assert all(not p.exists() for p in files)
    assert db.conn.execute("SELECT count(*) FROM voice_profiles").fetchone()[0] == 2
