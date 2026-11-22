"""Out-of-process sender: the same adapter serialization, never inbound connect."""
from pathlib import Path
from .client import Client
from .config import Settings
from .targets import parse_project_ref

async def send_standalone(pconfig,chat_id,message,*,thread_id=None,media_files=None,force_document=False,caption=None,transport=None):
    from .adapter import MaxAdapter
    from .plugin import register
    from gateway.platform_registry import platform_registry,PlatformEntry
    parsed=parse_project_ref(chat_id)
    if parsed is None:return {'error':'MAX requires an explicit user:/chat: target'}
    chat_id,parsed_thread=parsed
    thread_id=thread_id or parsed_thread
    # Normally already registered by native discovery. Isolated callers must use that too.
    if platform_registry.get('max') is None:
        return {'error':'MAX platform plugin is not registered'}
    settings=Settings.from_platform(pconfig)
    client=Client(settings.token,transport=transport,ca_file=pconfig.extra.get('ca_file'))
    adapter=MaxAdapter(pconfig,client=client)
    try:
        attachments=[]
        if media_files:
            adapter._state()
            for value in media_files:
                voice = False
                if isinstance(value, (tuple, list)):
                    if len(value) != 2 or type(value[1]) is not bool:
                        raise ValueError('Invalid native media descriptor')
                    value, voice = value
                path=Path(value)
                suffix=path.suffix.lower()
                kind='file' if force_document else ('audio' if voice else {'.png':'image','.jpg':'image','.jpeg':'image','.gif':'image','.webp':'image','.mp4':'video','.mov':'video','.mkv':'video','.webm':'video','.mp3':'audio','.wav':'audio','.m4a':'audio','.ogg':'audio','.opus':'audio','.flac':'audio'}.get(suffix,'file'))
                attachments.append(await adapter.media.upload(path,kind))
        # Open only plugin-owned provenance store, not ingress/locks/listeners.
        if thread_id:
            adapter._state()
        content = message if caption is None else caption
        if not isinstance(content, str):
            raise ValueError('MAX text/caption must be a string')
        result=await adapter._send_payload(chat_id,content,attachments,metadata={'thread_id':thread_id})
        if result.success:
            return {'success':True,'message_id':result.message_id,'continuation_message_ids':list(result.continuation_message_ids)}
        return {'error':result.error,'partial':result.raw_response}
    except (ValueError,TypeError,OSError,RuntimeError):
        return {'error':'MAX standalone delivery failed; do not replay an uncertain send automatically'}
    finally:
        await adapter.disconnect()
