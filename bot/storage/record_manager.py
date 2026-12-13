"""Typed convenience wrapper over TelegramStorage."""
class RecordManager:
    def __init__(self,storage): self.storage=storage
    async def save(self,type_,data,**kwargs): return await self.storage.save_record(type_,data,**kwargs)
    async def update(self,record_id,**kwargs): return await self.storage.update_record(record_id,**kwargs)
    async def try_transition(self,record_id,expected_status,new_status,data=None):
        return await self.storage.try_transition(record_id,expected_status,new_status,data=data)
    async def save_if_unique(self,type_,unique_fields,data,status="active"):
        return await self.storage.save_if_unique(type_,unique_fields,data,status=status)
    async def get(self,record_id): return await self.storage.get_record(record_id)
    async def delete(self,record_id): return await self.storage.delete_record(record_id)
    async def list(self,type_,status=None): return await self.storage.list_records(type_,status=status)
    async def find(self,type_,**field_equals):
        return await self.storage.search_records(type_,lambda r: all(r.data.get(k)==v for k,v in field_equals.items()))
    async def find_one(self,type_,**field_equals):
        rows=await self.find(type_,**field_equals); return rows[0] if rows else None
