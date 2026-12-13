"""Small async Groq Chat Completions client used by moderation services."""
from __future__ import annotations
import base64
import httpx
URL="https://api.groq.com/openai/v1/chat/completions"
class Response:
    def __init__(self,text): self.text=text
def _content(contents):
    if isinstance(contents,str): return contents
    parts=[]
    for item in contents:
        if isinstance(item,str): parts.append({"type":"text","text":item})
        elif isinstance(item,dict) and "data" in item:
            raw=base64.b64encode(item["data"]).decode()
            parts.append({"type":"image_url","image_url":{"url":f"data:{item.get('mime_type','image/jpeg')};base64,{raw}"}})
    return parts[0]["text"] if len(parts)==1 and parts[0].get("type")=="text" else parts
class Models:
    def __init__(self,key): self.key=key
    async def generate_content(self,model,contents,**kwargs):
        system=kwargs.pop("system_instruction",None)
        kwargs.pop("reasoning_effort",None); kwargs.pop("reasoning_format",None); kwargs.pop("include_reasoning",None)
        response_format=kwargs.pop("response_format",None)
        messages=[]
        if system: messages.append({"role":"system","content":str(system)})
        messages.append({"role":"user","content":_content(contents)})
        async with httpx.AsyncClient(timeout=30) as client:
            payload={"model":model,"messages":messages,**kwargs}
            if response_format is not None: payload["response_format"]=response_format
            response=await client.post(URL,headers={"Authorization":f"Bearer {self.key}"},json=payload)
            if response.status_code>=400:
                try: detail=response.json().get("error",{}).get("message",response.text)
                except Exception: detail=response.text
                raise httpx.HTTPStatusError(f"{response.status_code}: {detail}",request=response.request,response=response)
            return Response(response.json()["choices"][0]["message"]["content"])
class Aio:
    def __init__(self,key): self.models=Models(key)
class GroqClient:
    def __init__(self,api_key): self.aio=Aio(api_key)
