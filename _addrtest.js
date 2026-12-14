const state={caps:null};
const K_RC=[0x0000000000000001n,0x0000000000008082n,0x800000000000808an,0x8000000080008000n,0x000000000000808bn,0x0000000080000001n,0x8000000080008081n,0x8000000000008009n,0x000000000000008an,0x0000000000000088n,0x0000000080008009n,0x000000008000000an,0x000000008000808bn,0x800000000000008bn,0x8000000000008089n,0x8000000000008003n,0x8000000000008002n,0x8000000000000080n,0x000000000000800an,0x800000008000000an,0x8000000080008081n,0x8000000000008080n,0x0000000080000001n,0x8000000080008008n];
const K_ROT=[[0,36,3,41,18],[1,44,10,45,2],[62,6,43,15,61],[28,55,25,21,56],[27,20,39,8,14]];
const MASK64=(1n<<64n)-1n;
function rotl64(x,n){n=BigInt(n);return n===0n?x:((x<<n)|(x>>(64n-n)))&MASK64;}
function keccakF(A){
  for(let r=0;r<24;r++){
    const C=new Array(5),D=new Array(5);
    for(let x=0;x<5;x++)C[x]=A[x]^A[x+5]^A[x+10]^A[x+15]^A[x+20];
    for(let x=0;x<5;x++)D[x]=C[(x+4)%5]^rotl64(C[(x+1)%5],1);
    for(let x=0;x<5;x++)for(let y=0;y<5;y++)A[x+5*y]^=D[x];
    const B=new Array(25);
    for(let x=0;x<5;x++)for(let y=0;y<5;y++)B[y+5*((2*x+3*y)%5)]=rotl64(A[x+5*y],K_ROT[x][y]);
    for(let x=0;x<5;x++)for(let y=0;y<5;y++)A[x+5*y]=B[x+5*y]^((~B[((x+1)%5)+5*y])&MASK64&B[((x+2)%5)+5*y]);
    A[0]^=K_RC[r];
  }
}
function sha3_256(bytes){
  const rate=136;const st=new Array(25).fill(0n);
  const msg=new Uint8Array(bytes);
  const paddedLen=Math.ceil((msg.length+1)/rate)*rate;
  const block=new Uint8Array(paddedLen);block.set(msg);block[msg.length]=0x06;block[paddedLen-1]|=0x80;
  for(let off=0;off<paddedLen;off+=rate){
    for(let i=0;i<rate/8;i++){let v=0n;for(let j=7;j>=0;j--)v=(v<<8n)|BigInt(block[off+i*8+j]);st[i]^=v;}
    keccakF(st);
  }
  const out=new Uint8Array(32);
  for(let i=0;i<4;i++){let v=st[i];for(let j=0;j<8;j++){out[i*8+j]=Number(v&0xffn);v>>=8n;}}
  return out;
}
function bytesToHex(b){let s='';for(const x of b)s+=x.toString(16).padStart(2,'0');return s;}
function hexToBytes(h){const b=new Uint8Array(h.length/2);for(let i=0;i<b.length;i++)b[i]=parseInt(h.substr(i*2,2),16);return b;}
function strToBytes(s){return new TextEncoder().encode(s);}

// ── Small utils ──────────────────────────────────────────────────────
const $=id=>document.getElementById(id);
function esc(s){return String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));}
// esc() is HTML-context only — inside onclick="f('${...}')" the browser
// HTML-decodes &#39; back to ' BEFORE the JS runs, so a quote in the value
// breaks out of the string literal = XSS. jsq() escapes for the JS string
// literal first, then HTML-escapes for the attribute.
function jsq(s){return esc(String(s??'').replace(/\\/g,'\\\\').replace(/'/g,"\\'"));}
function toast(msg,type='info',ms=4000){
  const t=document.createElement('div');t.className='toast '+type;
  const icon=type==='success'?'✓':type==='error'?'✕':'ℹ';
  t.innerHTML=`<span>${icon}</span><span>${esc(msg)}</span>`;
  $('toasts').appendChild(t);
  setTimeout(()=>{t.classList.add('out');setTimeout(()=>t.remove(),300)},ms);
}
function copyText(txt,label){
  navigator.clipboard.writeText(txt).then(()=>toast((label||'Value')+' copied','success',2000)).catch(()=>toast('Copy failed','error'));
}
function copyEl(id){const el=$(id);if(el)copyText(el.textContent,'Snippet');}
function countUp(el,to,dec=0,dur=800){
  if(!el)return;
  const from=parseFloat(el.dataset.v||'0');el.dataset.v=to;
  const t0=performance.now();
  function f(t){const p=Math.min(1,(t-t0)/dur);const e=1-Math.pow(1-p,3);
    const v=from+(to-from)*e;
    el.textContent=dec?v.toLocaleString(undefined,{minimumFractionDigits:dec,maximumFractionDigits:dec}):Math.round(v).toLocaleString();
    if(p<1)requestAnimationFrame(f);}
  requestAnimationFrame(f);
}
function coinToUnits(s){
  s=String(s).trim();if(!s)return'0';
  const neg=s.startsWith('-');if(neg)s=s.slice(1);
  const[i,f='']= s.split('.');
  const frac=(f+'000000000000').slice(0,12);
  let v=(i||'0')+frac;v=v.replace(/^0+(?=\d)/,'');
  return(neg?'-':'')+v;
}
function unitsToCoin(u,dec=6){
  let s=String(u??'0').trim();
  if(/[eE]/.test(s)){const v=Number(s)/1e12;return isFinite(v)?v.toLocaleString(undefined,{maximumFractionDigits:4}):'—';}
  const neg=s.startsWith('-');if(neg)s=s.slice(1);
  s=s.padStart(13,'0');
  const i=s.slice(0,-12),f=s.slice(-12).replace(/0+$/,'');
  return(neg?'-':'')+(i||'0')+(f?'.'+f.slice(0,dec):'');
}
function fmtTime(ts){
  const n=Number(ts);if(!n)return'—';
  const d=n>1e12?new Date(n):new Date(n*1000);
  return d.toLocaleString(undefined,{month:'short',day:'numeric',hour:'2-digit',minute:'2-digit'});
}
function truncHash(h,n=10){return h?h.slice(0,n)+'…'+h.slice(-6):'—';}
function canonicalize(obj){
  if(obj===null)return'null';const t=typeof obj;
  if(t==='number')return String(obj);if(t==='string')return JSON.stringify(obj);
  if(t==='boolean')return obj?'true':'false';
  if(Array.isArray(obj))return'['+obj.map(canonicalize).join(',')+']';
  return'{'+Object.keys(obj).sort().map(k=>JSON.stringify(k)+':'+canonicalize(obj[k])).join(',')+'}';
}

// ── Client-side ML-DSA (WASM, FIPS 204) ─────────────────────────────
// The 32-byte seed fully determines the keypair — identical to the
// chain's dilithium-py derivation (verified interop both directions).
// Signing happens HERE: the secret seed never leaves this device, so
// /wallet/sign (server-assisted) is only a legacy fallback.
let _mldsaP=null;
async function mldsaLib(){if(!_mldsaP)_mldsaP=(await import('./mldsa.mjs')).default;return _mldsaP;}
function mldsaLevel(sigset){return({'ML-DSA-44':'ML_DSA_44','ML-DSA-65':'ML_DSA_65','ML-DSA-87':'ML_DSA_87'})[sigset]||'ML_DSA_65';}
async function pqLocalPubkey(seedHex,sigset){
  const M=await mldsaLib();const C=M[mldsaLevel(sigset)];
  return bytesToHex(await C.publicKey(hexToBytes(seedHex)));
}
async function pqLocalSign(seedHex,sigset,msgBytes){
  const M=await mldsaLib();const C=M[mldsaLevel(sigset)];
  const msg=msgBytes instanceof Uint8Array?msgBytes:strToBytes(String(msgBytes));
  return bytesToHex(await C.sign(msg,hexToBytes(seedHex),{}));
}
// Base58Check address derivation (matches crypto.address_from_pubkey —
// payload = SHA3-256(pubkey)[:20], checksum = double-SHA3-256[:4])
const B58A='123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz';
function b58encode(bytes){
  let zeros=0;while(zeros<bytes.length&&bytes[zeros]===0)zeros++;
  const digits=[];
  for(let i=zeros;i<bytes.length;i++){let carry=bytes[i];
    for(let j=0;j<digits.length;j++){carry+=digits[j]<<8;digits[j]=carry%58;carry=(carry/58)|0;}
    while(carry>0){digits.push(carry%58);carry=(carry/58)|0;}}
  let out='1'.repeat(zeros);
  for(let i=digits.length-1;i>=0;i--)out+=B58A[digits[i]];
  return out||'1';
}
function _addrFromDigest20(digest){
  const chk=sha3_256(sha3_256(digest)).slice(0,4);
  const full=new Uint8Array(24);full.set(digest);full.set(chk,20);
  const prefix=(state.caps&&state.caps.address_prefix)||'PQB';
  return prefix+b58encode(full);
}
function pqAddressFromPubkey(pkHex){
  return _addrFromDigest20(sha3_256(hexToBytes(pkHex)).slice(0,20));
}
// Multisig vault address — mirrors crypto.address_from_pubkeys:
// digest = SHA3-256(canonical({t, p:sorted(pubkey hex)}))[:20].
function pqMsigAddress(threshold,pkHexList){
  const digest=sha3_256(strToBytes(canonicalize({t:Number(threshold),p:pkHexList.slice().sort()}))).slice(0,20);
  return _addrFromDigest20(digest);
}

const pk='a'.repeat(64);
console.log('PKADDR',pqAddressFromPubkey(pk));
console.log('MSIG',pqMsigAddress(2,['b'.repeat(64),'c'.repeat(64)]));
