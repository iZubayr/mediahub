import asyncio
import json
import sys

import pytest

from app import audio_resources, music_source_client
from app.music_source_client import MusicSourceClient


@pytest.fixture
def worker(tmp_path):
    path=tmp_path/'worker.py'
    path.write_text('''import json,os,sys,time
for line in sys.stdin.buffer:
    args=json.loads(line)
    if args[0]=='wait':time.sleep(30)
    if args[0]=='invalid':print('x'*400,flush=True)
    else:print(json.dumps({'pid':os.getpid(),'args':args,**({'error':'safe'} if args[0]=='error' else {})}),flush=True)
''')
    return (sys.executable,'-u',str(path),'arg','a','b')


@pytest.mark.asyncio
async def test_reuses_one_worker_for_different_uncached_commands_and_reaps_on_close(worker):
    client=MusicSourceClient()
    try:
        code,first=await client.run((*worker,'download','one'),32768)
        assert code==0 and client.reserve_mb(56)==0
        code,second=await client.run((*worker,'download','two'),32768)
        assert code==0 and json.loads(first)['pid']==json.loads(second)['pid']
        assert json.loads(second)['args']==['download','two']
        assert client.commands==2
    finally:await client.close()
    assert client.process is None and client.reserve_mb(56)==56


@pytest.mark.asyncio
async def test_idle_expiry_frees_the_worker(worker,monkeypatch):
    monkeypatch.setattr(music_source_client,'IDLE_SECONDS',.03)
    client=MusicSourceClient()
    await client.run((*worker,'ok'),32768)
    process=client.process
    await asyncio.sleep(.1)
    await client.close()
    assert client.process is None and process.returncode is not None


@pytest.mark.asyncio
async def test_cancellation_kills_busy_worker_without_replaying_command(worker):
    client=MusicSourceClient()
    task=asyncio.create_task(client.run((*worker,'wait'),32768))
    while client.process is None:await asyncio.sleep(.01)
    process=client.process
    assert client.active
    audio_resources._release_idle_source_workers()
    assert client.process is process
    task.cancel()
    assert isinstance((await asyncio.gather(task,return_exceptions=True))[0],asyncio.CancelledError)
    assert process.returncode is not None and client.process is None
    await client.close()


@pytest.mark.asyncio
async def test_error_response_does_not_poison_next_command(worker):
    client=MusicSourceClient()
    assert (await client.run((*worker,'error'),32768))[0]==2
    assert (await client.run((*worker,'ok'),32768))[0]==0
    await client.close()


@pytest.mark.asyncio
async def test_invalid_or_excessive_response_discards_worker(worker):
    client=MusicSourceClient()
    with pytest.raises(ValueError):await client.run((*worker,'invalid'),128)
    assert client.process is None
    await client.close()


@pytest.mark.asyncio
async def test_memory_reclamation_kills_idle_worker_before_new_audio_work(worker):
    client=MusicSourceClient()
    await client.run((*worker,'ok'),32768)
    process=client.process
    audio_resources._release_idle_source_workers()
    await client.close()
    assert client.process is None and process.returncode is not None


@pytest.mark.asyncio
async def test_command_limit_forces_fresh_worker(worker,monkeypatch):
    monkeypatch.setattr(music_source_client,'MAX_COMMANDS',2)
    client=MusicSourceClient()
    first=json.loads((await client.run((*worker,'one'),32768))[1])
    await client.run((*worker,'two'),32768)
    assert client.process is None
    third=json.loads((await client.run((*worker,'three'),32768))[1])
    assert first['pid']!=third['pid']
    await client.close()
