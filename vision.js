"use strict";
(() => {
 const $v=id=>document.getElementById(id), video=$v('gaugeVideo'), start=$v('visionStart'), stop=$v('visionStop');
 const canvas=document.createElement('canvas'); let running=false,gen=0,timer=null,active=null,lastFrame=null,armRequested=false,startIntent=0;
 const saveFrame=$v('visionSaveFrame'), frameInfo=$v('visionFrameInfo'), preview=$v('visionPreview');
 const armInfo=document.createElement('p');armInfo.className='hint';armInfo.setAttribute('role','status');start.parentElement.after(armInfo);
 armInfo.textContent='Preview or start control. OFF / fault requires explicit restart.';
 saveFrame.onclick=()=>{if(!lastFrame)return;const url=URL.createObjectURL(lastFrame.blob),a=document.createElement('a');a.href=url;a.download='gauge-model-input-'+lastFrame.at.replace(/[:.]/g,'-')+'.jpg';document.body.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),3000);};
 const msg=s=>$v('visionMessage').textContent=s;
 function clear(){ $v('visionTemp').textContent='— °C'; $v('visionDecision').textContent='Not connected'; }
 function halt(){ startIntent++; if(running){window.analytics?.cameraStopped();if(token)fetch("/api/vision/stop",{method:"POST",headers:{Authorization:"Bearer "+token},keepalive:true}).catch(()=>{});}running=false;armRequested=false;gen++;clearTimeout(timer);if(active)active.abort();start.disabled=false;preview.disabled=false;stop.disabled=true;armInfo.textContent="Automatic control stopped. Explicit restart required.";clear();msg('Model stopped. No snapshots are being sent.'); }
 // Sequential inference, with a shorter wait between completed requests.
 function schedule(g){ if(running&&gen===g)timer=setTimeout(()=>tick(g),300); }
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
    const sent=Date.now();const perfSent=performance.now();
    lastFrame={blob,at:new Date(sent).toISOString()};saveFrame.disabled=false;frameInfo.textContent='Latest submitted JPEG: '+canvas.width+' × '+canvas.height+' · '+lastFrame.at+' · awaiting result';
    const r=await fetch('/api/vision',{method:'POST',headers:{Authorization:'Bearer '+token,'Content-Type':'image/jpeg'},body:blob,signal:controller.signal,cache:'no-store'});
    const j=await r.json();if(gen!==g||!running)return;if(!r.ok)throw Error(j.error||'HTTP '+r.status);
    frameInfo.textContent='Latest submitted JPEG: '+canvas.width+' × '+canvas.height+' · '+lastFrame.at+' · '+(typeof j.temperature==='number'?j.temperature.toFixed(2)+' °C':j.decision||'No valid reading')+' · inference request '+Math.round(performance.now()-perfSent)+' ms';
    $v('visionTemp').textContent=typeof j.temperature==='number'?j.temperature.toFixed(2)+' °C':'— °C';
    $v('visionDecision').textContent=j.decision||'No reading';
    window.analytics?.vision(j,sent,perfSent);
    if(armRequested){
     armRequested=false;
     if(!Number.isInteger(j.control_epoch)||typeof j.temperature!=='number'||!Number.isFinite(j.temperature)||j.temperature<0||j.temperature>=48||j.control_reason==='camera_overtemperature'||j.control_reason==='reference_invalid_or_hot'||j.control_reason==='local_fault_latched'){
      armInfo.textContent='Automatic start blocked: invalid or unsafe reading. Preview only; inspect and restart explicitly.';
     }else{
      const trial=window.analytics?.command('auto');
      try{
       const ar=await fetch('/api/command',{method:'POST',headers:{Authorization:'Bearer '+token,'Content-Type':'application/json'},body:JSON.stringify({mode:'auto',control_epoch:j.control_epoch}),signal:AbortSignal.timeout(4000)});
       const aj=await ar.json();if(gen!==g||!running){window.analytics?.ack(trial,false);return;}
       if(!ar.ok)throw Error(aj.error||'HTTP '+ar.status);
       window.analytics?.ack(trial,true);
       armInfo.textContent='Auto requested · awaiting Pico confirmation.';
      }catch(e){window.analytics?.ack(trial,false);if(gen===g&&running)armInfo.textContent='Start not confirmed: '+e.message+'. Inspect and restart explicitly.';}
     }
    }
    msg(j.models?.length?'3 model outputs: '+j.models.join(' / ')+' · Fast sequential refresh; hardware interlocks apply.'+(typeof j.difference==='number'?' · Camera/sensor Δ '+j.difference.toFixed(2)+' °C (diagnostic only)' :j.sensor_available===false?' · Pico offline; no comparison':''):'Point the camera at the full dial; check lighting and focus.');
   }finally{clearTimeout(timeout);if(active===controller)active=null;}
  }catch(e){if(gen===g&&running){armRequested=false;clear();window.analytics?.visionError();msg('Vision: '+e.message);armInfo.textContent='Vision interrupted. Check control status; no automatic heat restart.';}}
  finally{schedule(g);}
 }
 function begin(arm=false){if(running){if(arm){armRequested=true;start.disabled=true;armInfo.textContent='Waiting for a fresh reading to request automatic control.';}return true;}if(!token||!video.srcObject){msg('Start Camera first.');return false;}armRequested=arm===true;running=true;gen++;start.disabled=arm;preview.disabled=true;stop.disabled=false;armInfo.textContent=armRequested?'Waiting for the first valid model reading before one automatic start request.':'Preview only; no automatic start request.';msg('Starting model… first request may take longer.');tick(gen);return true;} async function requestStart(arm){
  const intent=++startIntent;
  if(!token){armInfo.textContent='Connect to the server first.';return;}
  if(!video.srcObject){start.disabled=true;preview.disabled=true;armInfo.textContent='Starting camera…';
   const ok=await window.thermalCamera?.start();
   if(intent!==startIntent||!token)return;
   if(!ok){start.disabled=false;preview.disabled=false;armInfo.textContent='Camera unavailable. Select a camera in Live control.';return;}
  }
  if(intent===startIntent)begin(arm);
 }
 window.addEventListener('thermal-status',e=>{if(!running||armRequested)return;const s=e.detail;if(!s){armInfo.textContent='Pico connection unavailable · check outputs.';return;}if(s.start_pending){armInfo.textContent='Automatic start queued · waiting for fresh grant.';}else if(s.session_armed&&s.connected){armInfo.textContent=s.paused?'Automatic session · Pico paused; check feedback.':'Automatic control active · no ON/OFF needed for normal cycles.';}else if(s.last_control_reason&&s.last_control_reason!=='startup'){armInfo.textContent='Control not armed · '+s.last_control_reason.replaceAll('_',' ')+'. Start AI explicitly to resume.';start.disabled=false;}});
 start.onclick=()=>requestStart(true);preview.onclick=()=>requestStart(false);window.thermalVision={start:()=>begin(false),stop:halt};window.addEventListener('thermal-camera-stopped',halt);
 for(const b of document.querySelectorAll('[data-mode="off"]'))b.addEventListener('click',()=>{startIntent++;armRequested=false;if(!running){start.disabled=false;preview.disabled=false;}armInfo.textContent='OFF requested. Explicit start required.';});
 stop.onclick=halt;$v('cameraStop').addEventListener('click',halt);$v('logout').addEventListener('click',halt);window.addEventListener('pagehide',halt);
})();
