import {createClient} from 'genlayer-js';
import {studionet} from 'genlayer-js/chains';
export const C='0x92061ceAc0D9FC0c55E66Eec0BcDa9f909E01150',X='https://explorer-studio.genlayer.com',CHAIN='0xf22f';
export const reader=createClient({chain:studionet});
export const plain=v=>v instanceof Map?Object.fromEntries([...v].map(([k,x])=>[k,plain(x)])):Array.isArray(v)?v.map(plain):typeof v==='bigint'&&v<=9007199254740991n?Number(v):v;
export const read=async(functionName,args=[])=>plain(await reader.readContract({address:C,functionName,args}));
export const wei=s=>{if(!/^\d+(\.\d{1,18})?$/.test(s))throw Error('Enter a valid GEN amount');const[a,b='']=s.split('.');return BigInt(a+b.padEnd(18,'0'))};
export const gen=v=>{const s=String(v).padStart(19,'0');return (s.slice(0,-18)+'.'+s.slice(-18)).replace(/\.?0+$/,'')+' GEN'};
export const clean=s=>s.replace(/\0/g,' ').split(/\s+/).filter(Boolean).join(' ');
export const hex=b=>'0x'+[...new Uint8Array(b)].map(x=>x.toString(16).padStart(2,'0')).join('');
export async function commit(f,account){const out=[];for(const v of['stemma-seal-v1',account.toLowerCase(),f.title,f.abstract,f.url,f.hash,f.declared,f.salt]){const b=new TextEncoder().encode(v),n=b.length;out.push(n>>>24,n>>>16&255,n>>>8&255,n&255,...b)}return hex(await crypto.subtle.digest('SHA-256',new Uint8Array(out)))}
