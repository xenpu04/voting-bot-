"""Versioned storage record envelope."""
from __future__ import annotations
import time,uuid
from dataclasses import dataclass,field
from typing import Any
def new_id(prefix:str)->str: return f"{prefix}_{uuid.uuid4().hex[:12]}"
@dataclass
class Record:
    type:str
    id:str
    version:int
    status:str
    data:dict[str,Any]
    created_at:float=field(default_factory=time.time)
    updated_at:float=field(default_factory=time.time)
    message_id:int|None=None
    def to_wire(self):
        return {"type":self.type,"id":self.id,"version":self.version,"status":self.status,
                "created_at":self.created_at,"updated_at":self.updated_at,"data":self.data,
                "message_id":self.message_id}
    @staticmethod
    def from_wire(payload,message_id=None):
        return Record(payload["type"],payload["id"],int(payload.get("version",1)),
                      payload.get("status","active"),payload.get("data",{}),
                      float(payload.get("created_at",time.time())),
                      float(payload.get("updated_at",time.time())),
                      message_id if message_id is not None else payload.get("message_id"))
