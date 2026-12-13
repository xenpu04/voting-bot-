"""Optional image moderation; uncertainty always goes to manual review."""
from __future__ import annotations
import json,logging,os
from telegram import Bot
from services.ai_moderation import Classification
from services.groq_client import GroqClient
logger=logging.getLogger("image_moderation")
IMAGE_MODEL=os.getenv("GROQ_IMAGE_MODERATION_MODEL","qwen/qwen3.8-27b")
IMAGE_PROMPT='Classify this giveaway image as SAFE, SUSPICIOUS or REJECT. Return JSON only with classification and neutral category reason. Uncertain => SUSPICIOUS.'
class ImageModerationService:
    def __init__(self,bot:Bot,pool,client_factory=GroqClient): self.bot=bot; self.pool=pool; self.factory=client_factory
    async def classify_photo(self,file_id):
        key=self.pool.get_available_key()
        if key is None: return Classification.UNCERTAIN,"AI image moderation unavailable"
        try:
            tgfile=await self.bot.get_file(file_id); image=bytes(await tgfile.download_as_bytearray())
            client=self.factory(api_key=key.key)
            response=await client.aio.models.generate_content(model=IMAGE_MODEL,contents=[IMAGE_PROMPT,{"mime_type":"image/jpeg","data":image}],max_completion_tokens=200)
            data=json.loads((response.text or "").strip().replace(chr(96),""))
            result=Classification(str(data.get("classification","SUSPICIOUS")).upper())
            if result in (Classification.PERMANENT_BAN,Classification.SEVERE_REJECT): result=Classification.REJECT
            self.pool.report_success(key)
            return result,str(data.get("reason",""))[:180]
        except Exception as exc:
            self.pool.report_failure(key,type(exc).__name__)
            logger.warning("Image moderation failed (%s)",type(exc).__name__)
            return Classification.UNCERTAIN,"AI image review unavailable"
