"use strict";
(() => {
 const $v=id=>document.getElementById(id), video=$v('gaugeVideo'), start=$v('visionStart'), stop=$v('visionStop');
 const canvas=document.createElement('canvas'); let running=false,gen=0,timer=null,active=null;
 const msg=s=>$v('visionMessage').textContent=s;
 function clear(){ $v('visionTemp').textContent='— °C'; $v('visionDecision').textContent='Not connected'; }
 function halt(){ if(running){window.analytics?.cameraStopped();if(token)fetch("/api/vision/stop",{method:"POST",headers:{Authorization:"Bearer "+token},keepalive:true}).catch(()=>{});}running=false;gen++;clearTimeout(timer);if(active)active.abort();start.disabled=false;stop.disabled=true;clear();msg('Model stopped. No snapshots are being sent.'); }
 // Sequential inference, with a shorter wait between completed requests.
 function schedule(g){ if(running&&gen===g)timer=setTimeout(()=>tick(g),1500); }
 async function tick(g){
  if(!running||gen!==g)return;
  if(!token||!video.srcObject){halt();msg('Start the camera and sign in before enabling the model.');return;}if(video.readyState<2){schedule(g);return;}
  try{
   const ratio=Math.min(1,960/Math.max(video.videoWidth,video.videoHeight));canvas.width=Math.max(1,Math.round(video.videoWidth*ratio));canvas.height=Math.max(1,Math.round(video.videoHeight*ratio));
   canvas.getContext('2d').drawImage(video,0,0,canvas.width,canvas.height);
   const blob=await new Promise(resolve=>canvas.toBlob(resolve,'image/jpeg',0.82));
   if(gen!==g||!running)return;if(!blob||blob.size>524288)throw Error('Frame too large');
   const controller=new AbortController();active=controller;const timeout=setTimeout(()=>controller.abort(),5000);
   try{
    const sent=Date.now();const perfSent=performance.now();const r=await fetch('/api/vision',{method:'POST',headers:{Authorization:'Bearer '+token,'Content-Type':'image/jpeg'},body:blob,signal:controller.signal,cache:'no-store'});
    const j=await r.json();if(gen!==g||!running)return;if(!r.ok)throw Error(j.error||'HTTP '+r.status);
    $v('visionTemp').textContent=typeof j.temperature==='number'?j.temperature.toFixed(2)+' °C':'— °C';
    $v('visionDecision').textContent=j.decision||'No reading';
    window.analytics?.vision(j,sent,perfSent);
    msg(j.models?.length?'3 model outputs: '+j.models.join(' / ')+' · Fast sequential refresh; hardware interlocks apply.'+(typeof j.difference==='number'?' · Raw Δ '+j.difference.toFixed(2)+' °C (control limit '+j.max_difference+' °C)'+(typeof j.calibrated_difference==='number'?' · Calibrated Δ '+j.calibrated_difference.toFixed(2)+' °C (analysis only)':''):j.sensor_available===false?' · Pico offline; no comparison':''):'Point the camera at the full dial; check lighting and focus.');
   }finally{clearTimeout(timeout);if(active===controller)active=null;}
  }catch(e){if(gen===g&&running){clear();window.analytics?.visionError();msg('Vision: '+e.message);}}
  finally{schedule(g);}
 }
 function begin(){if(running)return true;if(!token||!video.srcObject){msg('Start Camera first.');return false;}running=true;gen++;start.disabled=true;stop.disabled=false;msg('Starting model… first request may take longer.');tick(gen);return true;} start.onclick=begin;window.thermalVision={start:begin,stop:halt};window.addEventListener('thermal-camera-stopped',halt);
 stop.onclick=halt;$v('cameraStop').addEventListener('click',halt);$v('logout').addEventListener('click',halt);window.addEventListener('pagehide',halt);
})();
