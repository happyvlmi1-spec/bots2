# -*- coding: utf-8 -*-
import asyncio, logging, os, ssl

# MAX uses a certificate chain trusted by the Windows certificate store.
# truststore makes httpx/Python use that system store instead of an isolated CA bundle.
try:
 import truststore
 _ca_file=os.getenv('MAX_CA_FILE','').strip()
 SSL_CONTEXT=ssl.create_default_context(cafile=_ca_file) if _ca_file else truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
except ImportError:
 SSL_CONTEXT=True

import httpx
log=logging.getLogger('max_api')
class MaxAPIError(RuntimeError): pass
class MaxAPI:
 def __init__(self,token,base='https://platform-api2.max.ru'):
  self.base=base.rstrip('/'); self.client=httpx.AsyncClient(headers={'Authorization':token},timeout=90,verify=SSL_CONTEXT)
 async def close(self): await self.client.aclose()
 async def request(self,method,path,params=None,body=None,retries=3):
  for n in range(retries):
   try:
    r=await self.client.request(method,self.base+path,params=params,json=body)
    if r.status_code==429 and n+1<retries: await asyncio.sleep(n+1); continue
    if r.status_code>=400: raise MaxAPIError(f'{r.status_code}: {r.text[:400]}')
    return r.json() if r.content else {}
   except (httpx.TimeoutException,httpx.TransportError):
    if n+1>=retries: raise
    await asyncio.sleep(n+1)
 @staticmethod
 def keyboard(rows):
  out=[]
  for row in rows or []:
   rr=[]
   for x in row:
    text,value,*kind=x; typ=kind[0] if kind else 'callback'; b={'type':typ,'text':text}
    if typ=='link': b['url']=value
    else: b['payload']=str(value)
    rr.append(b)
   out.append(rr)
  return {'type':'inline_keyboard','payload':{'buttons':out}}
 async def send(self,uid,text='',keyboard=None,attachments=None):
  body={'text':(text or '')[:4000],'format':'markdown','attachments':list(attachments or [])}
  if keyboard: body['attachments'].append(self.keyboard(keyboard))
  if not body['attachments']: body.pop('attachments')
  return await self.request('POST','/messages',{'user_id':int(uid)},body)
 async def chunks(self,uid,text,keyboard=None):
  parts=[]; buf=''
  for line in (text or '').splitlines(True):
   if len(buf)+len(line)>3900 and buf: parts.append(buf); buf=''
   while len(line)>3900: parts.append(line[:3900]); line=line[3900:]
   buf+=line
  if buf or not parts: parts.append(buf or '…')
  for i,p in enumerate(parts): await self.send(uid,p,keyboard if i==len(parts)-1 else None)
 async def answer(self,cid):
  return await self.request('POST','/answers',{'callback_id':cid},{})
 async def updates(self,marker=None):
  p={'timeout':30,'types':'message_created,message_callback,bot_started'}
  if marker is not None:p['marker']=marker
  return await self.request('GET','/updates',p,retries=2)
 async def upload(self,data,typ,filename,mime):
  info=await self.request('POST','/uploads',{'type':typ}); r=await self.client.post(info['url'],files={'data':(filename,data,mime)},timeout=120)
  if r.status_code>=400: raise MaxAPIError(r.text[:400])
  return {'type':typ,'payload':r.json()}
 async def image(self,uid,data,caption='',keyboard=None):
  a=await self.upload(data,'image','astro.png','image/png'); return await self.send(uid,caption,keyboard,[a])
 async def file(self,uid,data,name,caption=''):
  a=await self.upload(data,'file',name,'application/octet-stream'); return await self.send(uid,caption,None,[a])
 async def me(self): return await self.request('GET','/me')
 async def commands(self,commands): return await self.request('PATCH','/me/commands',body={'commands':commands})
