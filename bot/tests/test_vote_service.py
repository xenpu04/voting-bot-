import pytest
from services.vote_service import VoteError,VoteService


class FakeRecord:
    def __init__(self,record_id,type_,status,data): self.id=record_id;self.type=type_;self.status=status;self.data=data


class FakeRecords:
    def __init__(self): self.items={}
    async def get(self,key): return self.items.get(key)
    async def save_if_unique(self,type_,unique_fields,data,status="active"):
        for rec in self.items.values():
            if rec.type==type_ and all(rec.data.get(k)==v for k,v in unique_fields.items()):
                return rec,False
        rec=FakeRecord(f"{type_}_{len(self.items)+1}",type_,status,data);self.items[rec.id]=rec;return rec,True
    async def update(self,key,data=None,status=None):
        rec=self.items[key];rec.data.update(data or {})
        if status:rec.status=status
        return rec


class FakeAudit:
    async def log(self,*args,**kwargs): return None


@pytest.mark.asyncio
async def test_vote_is_idempotent_per_entry_in_multi_mode():
    records=FakeRecords()
    records.items["gw"]=FakeRecord("gw","GIVEAWAY","ACTIVE",{"state":"ACTIVE","multi_vote_enabled":True})
    records.items["entry"]=FakeRecord("entry","PARTICIPANT","approved",{"giveaway_id":"gw","telegram_id":77,"votes":0})
    service=VoteService(records,FakeAudit())
    await service.cast_vote("gw","entry",88)
    with pytest.raises(VoteError,match="already_voted"):
        await service.cast_vote("gw","entry",88)
    assert records.items["entry"].data["votes"]==1


@pytest.mark.asyncio
async def test_single_mode_allows_one_total_vote_per_account():
    records=FakeRecords()
    records.items["gw"]=FakeRecord("gw","GIVEAWAY","ACTIVE",{"state":"ACTIVE","multi_vote_enabled":False})
    records.items["entry1"]=FakeRecord("entry1","PARTICIPANT","approved",{"giveaway_id":"gw","telegram_id":77,"votes":0})
    records.items["entry2"]=FakeRecord("entry2","PARTICIPANT","approved",{"giveaway_id":"gw","telegram_id":78,"votes":0})
    service=VoteService(records,FakeAudit())
    await service.cast_vote("gw","entry1",88)
    with pytest.raises(VoteError,match="already_voted"):
        await service.cast_vote("gw","entry2",88)
