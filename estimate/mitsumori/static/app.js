// CSP対応のため、画面の動きはすべてこのファイルに置く(インラインJSなし)
document.addEventListener('submit', e => {
  const c = e.target.dataset.confirm;
  if (c && !confirm(c)) e.preventDefault();
});

document.addEventListener('click', e => { if (e.target.closest('[data-print]')) window.print(); });

// 計測行: 区分に応じて入力欄を切り替え、概算値をその場で表示(確定値は保存後にサーバーが計算)
function r2(x){ return (Math.round(x*100+1e-9)/100).toFixed(2); }
function syncMeas(row){
  const sel = row.querySelector('.mkey'); if(!sel) return;
  const opt = sel.selectedOptions[0]; const kind = opt ? opt.dataset.kind : 'area';
  const seal = sel.value==='SEAL_NEW' || sel.value==='SEAL_ADD';
  const show = (cls, on) => row.querySelectorAll(cls).forEach(el => el.classList.toggle('vh', !on));
  show('.f-w', kind!=='count'); show('.f-h', kind==='area'); show('.f-jw', seal); show('.f-jd', seal);
  const g = s => parseFloat((row.querySelector(s)||{}).value||'0')||0;
  const n = g('.f-n')||1; let v = kind==='area' ? g('.f-w')*g('.f-h')*n : kind==='length' ? g('.f-w')*n : n;
  const out = row.querySelector('.mprev'); if(out) out.textContent = '≒ '+r2(v)+' '+(opt?opt.dataset.unit:'');
}
document.querySelectorAll('.mrow').forEach(row => {
  syncMeas(row); row.addEventListener('input', () => syncMeas(row)); row.addEventListener('change', () => syncMeas(row));
});

// 明細行: 数量の出所(計測連動/手入力)で入力欄を切り替え
document.querySelectorAll('.lrow').forEach(row => {
  const sel = row.querySelector('.qkey'), man = row.querySelector('.qman'); if(!sel||!man) return;
  const f = () => { man.disabled = !!sel.value; man.classList.toggle('vh', !!sel.value); };
  sel.addEventListener('change', f); f();
});

// 写真上の計測ツール(基準線で縮尺を決め、長さ/面積を測る。正面から撮った平面のみ有効な参考値)
(function(){
  const box = document.getElementById('ptool'); if(!box) return;
  const img = document.getElementById('pimg'), cv = document.getElementById('pcv'), ctx = cv.getContext('2d');
  const st = {mode:null, pts:[], scale:null, ref:[], res:null};
  const $ = id => document.getElementById(id);
  function size(){ cv.width = img.naturalWidth; cv.height = img.naturalHeight; draw(); }
  function pos(e){ const r = img.getBoundingClientRect(); return [(e.clientX-r.left)*img.naturalWidth/r.width, (e.clientY-r.top)*img.naturalHeight/r.height]; }
  const dist = (a,b)=>Math.hypot(a[0]-b[0],a[1]-b[1]);
  function line(p, col, close){
    if(!p.length) return; ctx.strokeStyle=col; ctx.fillStyle=col; ctx.lineWidth=Math.max(3,img.naturalWidth/400);
    ctx.beginPath(); ctx.moveTo(p[0][0],p[0][1]); p.slice(1).forEach(q=>ctx.lineTo(q[0],q[1])); if(close&&p.length>2) ctx.closePath(); ctx.stroke();
    p.forEach(q=>{ctx.beginPath();ctx.arc(q[0],q[1],ctx.lineWidth*1.6,0,7);ctx.fill();});
  }
  function draw(){ ctx.clearRect(0,0,cv.width,cv.height); line(st.ref,'#e6a700',false); line(st.pts, st.mode==='area'?'#d12':'#12a', st.mode==='area'); }
  function msg(t){ $('pmsg').textContent = t; }
  function setMode(m){ st.mode=m; st.pts=[]; draw();
    msg({ref:'基準にする長さ(スケール・定規・既知寸法の窓枠など)の両端を2回クリック',length:'測りたい線を順にクリック(折れ線可)。終わったら「確定」',area:'測りたい面の角を順にクリック。終わったら「確定」'}[m]); }
  box.addEventListener('click', e => {
    if(!st.mode) return; const p = pos(e);
    if(st.mode==='ref'){ st.ref.push(p); if(st.ref.length>2) st.ref=[p]; draw(); if(st.ref.length===2) $('refrow').classList.remove('hide'); }
    else { st.pts.push(p); draw(); }
  });
  $('m-ref').onclick = ()=>{ st.ref=[]; setMode('ref'); };
  $('m-len').onclick = ()=>{ if(!st.scale) return msg('先に基準線を設定してください'); setMode('length'); };
  $('m-area').onclick = ()=>{ if(!st.scale) return msg('先に基準線を設定してください'); setMode('area'); };
  $('m-clear').onclick = ()=>{ st.pts=[]; draw(); };
  $('refset').onclick = ()=>{ const L = parseFloat($('reflen').value); if(st.ref.length<2||!(L>0)) return msg('基準線の2点と実寸(m)を入力してください');
    st.scale = L/dist(st.ref[0],st.ref[1]); $('scaleinfo').textContent = '縮尺: 1000px = '+(st.scale*1000).toFixed(3)+' m (基準 '+L+' m)'; st.refLen=L; st.mode=null; msg('基準を設定しました。長さ/面積を測れます'); };
  $('m-fin').onclick = ()=>{
    if(!st.scale||st.pts.length<2) return msg('2点以上をクリックしてください'); let v, key;
    if(st.mode==='length'){ v=0; for(let i=1;i<st.pts.length;i++) v+=dist(st.pts[i-1],st.pts[i])*st.scale; key='length'; }
    else { if(st.pts.length<3) return msg('3点以上必要です'); let a=0; const p=st.pts; for(let i=0;i<p.length;i++){const q=p[(i+1)%p.length]; a+=p[i][0]*q[1]-q[0]*p[i][1];} v=Math.abs(a)/2*st.scale*st.scale; key='area'; }
    $('mval').value = v.toFixed(2); $('mkind').textContent = key==='length' ? '長さ(m)' : '面積(㎡)';
    $('mbasis').value = '写真計測(基準 '+st.refLen+'m / 正面撮影前提の参考値)';
    document.querySelectorAll('#mkey option').forEach(o=>{ o.hidden = o.dataset.kind!==key; }); const first=[...document.querySelectorAll('#mkey option')].find(o=>!o.hidden); if(first) $('mkey').value=first.value;
    $('mform').classList.remove('hide'); msg('測定値を入力欄に反映しました。登録後は必ず現地で実測確認してください');
  };
  if(img.complete) size(); else img.addEventListener('load', size);
})();
