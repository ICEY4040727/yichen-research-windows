/** Execute the candidate expression only against fake DOM objects. No pixels or browser. */
const fs=require('node:fs'),vm=require('node:vm');
const {url,expr}=JSON.parse(fs.readFileSync(0,'utf8'));
function node(innerText='',mapping={},props={}) {
  return {innerText,querySelectorAll(sel){return mapping[sel]??[]},querySelector(sel){return this.querySelectorAll(sel)[0]??null},getBoundingClientRect(){return {height:100,width:100,top:100,left:10,right:110,bottom:200}},...props};
}
async function run(name) {
 const target=name==='wrongId'?url.slice(0,-1)+'7':url;
 const u=new URL(target),{origin,hostname,pathname}=u;
 const title='公开样本测试节目';
 let draws=0,requests=0;
 const v=node('',{}, {duration:31.2,readyState:4,videoWidth:720,videoHeight:1280,currentSrc:'fake-content',isConnected:true,mediaKeys:name==='protected'?{}:null,ended:false,paused:false,seeking:false,currentTime:1});
 const info=node('',{h1:[node(title)],'[data-e2e="detail-video-publish-time"]':[node('发布时间：2026-10-10 10:10')]});
 const player=node('00:02 / 00:31',{'video':[v]});
 const detail=node('',{'[data-e2e="detail-video-info"]':[info],'[data-e2e="player-container"]':[player]});
 const bag={'[data-e2e="video-detail"]':[detail]};
 const doc=node('',bag,{title:title+' - 抖音',body:{innerText:''},createElement(s){requests++;return {getContext(){return {drawImage(){draws++}}},toDataURL(){return 'data:image/jpeg;base64,dummy';}}}});
 const here={origin,hostname,pathname,href:target,search:u.search,hash:u.hash};
 const timers=(fn,ms)=>{
   v.currentTime+=.34;
   if(draws===2){
     if(name==='changePath'){here.href=target.slice(0,-1)+'1';here.pathname=pathname.slice(0,-1)+'1';}
     if(name==='changeSource')v.currentSrc='other-content';
     if(name==='changeTitle')doc.title='其他作品';
     if(name==='midVerify')doc.body.innerText='请先完成验证，才能继续访问';
     if(name==='midLogin')doc.body.innerText='请先登录';
     if(name==='midEnglish')doc.body.innerText='Sign in to continue';
     if(name==='midProtected')v.mediaKeys={};
     if(name==='midGate')bag['[role="dialog"], input[type="password"], .SignFlow']=[node('login')];
     if(name==='midPassword')bag['[role="dialog"] input[type="password"]']=[node('')];
     if(name==='midHidden')v.opacity='0';
     if(name==='midNewPlayer')detail.querySelectorAll=sel=>sel==='[data-e2e="player-container"]'?[node('other')]:[];
   }
   fn();
 };
 const scope={document:doc,location:here,innerWidth:1200,innerHeight:800,getComputedStyle:el=>({visibility:'visible',opacity:el.opacity??'1'}),setTimeout:timers};
 const r=await vm.runInNewContext(expr,scope,{timeout:1000});
 return {correctPage:target===url,requests,draws,sameVideo:r.same_video??false,samples:(r.samples||[]).length,blocked:r.blocked};
}
(async()=>{const result={}; for (const t of ['good','wrongId','protected','changePath','changeSource','changeTitle','midProtected','midVerify','midLogin','midEnglish','midGate','midPassword','midHidden','midNewPlayer'])result[t]=await run(t);console.log(JSON.stringify(result,null,2));})();
