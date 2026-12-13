"""Persistent record store with atomic local snapshot and Telegram audit queue.

Telegram Bot API cannot fetch arbitrary historical chat messages, so restore
uses the persistent snapshot/ encrypted backup rather than pretending to replay
the private storage chat. Each record version is also posted to that chat for
human-readable audit.
"""
from __future__ import annotations
import asyncio,json,logging,os,time
from pathlib import Path
from telegram import Bot
from telegram.error import TelegramError
from storage.models import Record,new_id

logger=logging.getLogger("storage")
SNAPSHOT_DIR=Path(os.getenv("DATABASE_DIR","runtime_cache"))
SNAPSHOT_PATH=SNAPSHOT_DIR/"snapshot.json"

class TelegramStorage:
    def __init__(self,bot:Bot,storage_chat_id:int):
        self.bot=bot; self.storage_chat_id=int(storage_chat_id)
        self._lock=asyncio.Lock(); self._by_id={}; self._by_type={}
        self._queue=asyncio.Queue(); self._writer_task=None
        self._write_failures=0; self._last_write_ok=None; self._last_write_error=None; self._pending=0
        SNAPSHOT_DIR.mkdir(parents=True,exist_ok=True)
    def start(self):
        if self._writer_task is None or self._writer_task.done(): self._writer_task=asyncio.create_task(self._writer_loop())
    async def stop(self):
        if self._writer_task:
            await self._queue.join(); self._writer_task.cancel()
            try: await self._writer_task
            except asyncio.CancelledError: pass
            self._writer_task=None
    def _index(self,rec):
        self._by_id[rec.id]=rec; self._by_type.setdefault(rec.type,set()).add(rec.id)
    def _persist(self):
        SNAPSHOT_DIR.mkdir(parents=True,exist_ok=True)
        tmp=SNAPSHOT_PATH.with_suffix(".tmp")
        payload={"saved_at":time.time(),"records":{key:rec.to_wire() for key,rec in self._by_id.items()}}
        with tmp.open("w",encoding="utf-8") as f:
            json.dump(payload,f,ensure_ascii=False,separators=(",",":")); f.flush(); os.fsync(f.fileno())
        try: os.chmod(tmp,0o600)
        except OSError: pass
        os.replace(tmp,SNAPSHOT_PATH)
    async def rebuild_indexes(self):
        loaded=0; corrupt=0
        if SNAPSHOT_PATH.exists():
            try:
                payload=json.loads(SNAPSHOT_PATH.read_text(encoding="utf-8"))
                for key,item in payload.get("records",{}).items():
                    try: self._index(Record.from_wire(item)); loaded+=1
                    except Exception: corrupt+=1; logger.warning("Skipped a malformed record during snapshot recovery")
            except Exception: logger.exception("Snapshot could not be read")
        else: self._persist()
        return {"loaded":loaded,"corrupt":corrupt}
    def _queue_record(self,record):
        self._pending+=1; self._queue.put_nowait(record)
    async def save_record(self,type_,data,status="active",record_id=None):
        async with self._lock:
            rec=Record(type_,record_id or new_id(type_.lower()),1,status,dict(data))
            self._index(rec); self._persist(); self._queue_record(rec); return rec
    async def update_record(self,record_id,data=None,status=None):
        async with self._lock:
            current=self._by_id.get(record_id)
            if current is None:return None
            rec=Record(current.type,current.id,current.version+1,status or current.status,
                       {**current.data,**(data or {})},created_at=current.created_at)
            self._index(rec); self._persist(); self._queue_record(rec); return rec
    async def try_transition(self,record_id,expected_status,new_status,data=None):
        async with self._lock:
            current=self._by_id.get(record_id)
            if current is None or current.status!=expected_status:return None
            rec=Record(current.type,current.id,current.version+1,new_status,{**current.data,**(data or {})},created_at=current.created_at)
            self._index(rec); self._persist(); self._queue_record(rec); return rec
    async def save_if_unique(self,type_,unique_fields,data,status="active"):
        async with self._lock:
            for record_id in tuple(self._by_type.get(type_,set())):
                rec=self._by_id[record_id]
                if all(rec.data.get(k)==v for k,v in unique_fields.items()):
                    return rec,False
            rec=Record(type_,new_id(type_.lower()),1,status,dict(data))
            self._index(rec); self._persist(); self._queue_record(rec); return rec,True
    async def get_record(self,record_id): return self._by_id.get(record_id)
    async def list_records(self,type_,status=None):
        rows=[self._by_id[x] for x in self._by_type.get(type_,set())]
        if status is not None: rows=[x for x in rows if x.status==status]
        return sorted(rows,key=lambda x:x.created_at)
    async def search_records(self,type_,predicate): return [x for x in await self.list_records(type_) if predicate(x)]
    async def delete_record(self,record_id):
        async with self._lock:
            rec=self._by_id.pop(record_id,None)
            if rec is None:return False
            self._by_type.get(rec.type,set()).discard(record_id); self._persist()
        if rec.message_id:
            try: await self.bot.delete_message(self.storage_chat_id,rec.message_id)
            except TelegramError: pass
        return True
    async def _writer_loop(self):
        while True:
            rec=await self._queue.get()
            try:
                for attempt in range(3):
                    try:
                        message=await self.bot.send_message(self.storage_chat_id,self._format(rec),parse_mode="HTML")
                        rec.message_id=message.message_id; self._last_write_ok=time.time(); self._last_write_error=None; self._write_failures=0
                        async with self._lock:self._persist()
                        break
                    except TelegramError as exc:
                        self._write_failures+=1; self._last_write_error=type(exc).__name__
                        if attempt<2: await asyncio.sleep(1.5*(attempt+1))
                        else: logger.error("Storage audit post failed after retries (%s)",type(exc).__name__)
            finally:
                self._pending=max(0,self._pending-1); self._queue.task_done()
    @staticmethod
    def _format(rec):
        body=json.dumps(rec.to_wire(),ensure_ascii=False,default=str)
        safe=body.replace("&","&amp;").replace("<","&lt;").replace(">","&gt;")
        return f"<b>STORAGE_RECORD</b>\nType: {rec.type}\nID: {rec.id}\nVersion: {rec.version}\n<pre>{safe[:3500]}</pre>"
    def health(self):
        return {"records":len(self._by_id),"last_write_ok":self._last_write_ok,
                "last_write_error":self._last_write_error,"consecutive_failures":self._write_failures,
                "pending_writes":self._pending,"status":"ONLINE" if not self._write_failures else "DEGRADED"}
