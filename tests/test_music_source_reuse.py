from pathlib import Path

from app import full_music_source


def test_reused_client_resets_paths_limits_hooks_and_search_flags(tmp_path,monkeypatch):
    import yt_dlp
    clients=[]
    calls=[]

    class Downloader:
        def __init__(self,params,*,auto_init):
            self.params=params
            self._progress_hooks=[]
            clients.append(self)
        def add_info_extractor(self,extractor):pass
        def close(self):pass
        def extract_info(self,url,download):
            calls.append(url)
            assert self.params.get('skip_download') is False
            if url.startswith('ytsearch'):
                assert self.params['extract_flat']=='in_playlist'
                return {'entries':[{'id':'AAAAAAAAAAA','title':'Song','channel':'Artist','duration':180}]}
            assert self.params['extract_flat'] is False
            target=Path(self.params['outtmpl']['default'])
            self._progress_hooks[0]({'downloaded_bytes':3000 if 'second' in str(target) else 1000})
            target.write_bytes(b'audio')
            return {'id':'AAAAAAAAAAA','duration':180,'ext':'m4a','vcodec':'none','acodec':'mp4a.40.2'}

    monkeypatch.setattr(yt_dlp,'YoutubeDL',Downloader)
    monkeypatch.setattr(full_music_source,'_reuse_clients',True)
    monkeypatch.setattr(full_music_source,'_shared_client',None)
    first=tmp_path/'first.media';second=tmp_path/'second.media'
    metadata='{"title":"Song","artist":"Artist","duration":180}'
    full_music_source.prepare(metadata,str(first),2048,600)
    full_music_source.prepare(metadata,str(second),4096,600)
    assert len(clients)==1
    assert len(calls)==4 and first.read_bytes()==second.read_bytes()==b'audio'
    assert clients[0].params['max_filesize']==4096
    assert clients[0].params['cookiefile'] is None
    assert not clients[0].params.get('check_formats')


def test_protocol_rejects_oversize_commands_without_execution(monkeypatch):
    import io
    import sys
    monkeypatch.setattr(sys,'argv',['worker','serve'])
    monkeypatch.setattr(sys,'stdin',io.TextIOWrapper(io.BytesIO(b'['+b' '*8193+b']\n')))
    monkeypatch.setattr(full_music_source,'_shared_client',None)
    monkeypatch.setattr(full_music_source,'_reuse_clients',False)
    calls=[]
    monkeypatch.setattr(full_music_source,'_command',lambda args:calls.append(args))
    assert full_music_source.main()==2
    assert not calls
