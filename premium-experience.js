(()=>{'use strict';
const q=document.getElementById('px-query');if(!q)return;
const el=id=>document.getElementById(id),make=(tag,text)=>{const n=document.createElement(tag);n.textContent=text;return n};
const key='wt-premium:'+ (document.querySelector('header p strong')?.textContent||'chef').toLowerCase();
let prefs={};try{prefs=JSON.parse(localStorage.getItem(key)||'{}')||{}}catch{}
const save=()=>{try{localStorage.setItem(key,JSON.stringify(prefs))}catch{}};
const links=[...document.querySelectorAll('#wtm-main-nav a')].filter(a=>a.getAttribute('href')!='/logout').map(a=>({url:a.getAttribute('href'),name:a.textContent.trim()}));
const allowed=new Map(links.map(a=>[a.url,a.name]));let players=[],loaded=false,pending=false;
const normalize=s=>String(s??'').normalize('NFD').replace(/[\u0300-\u036f]/g,'').toLowerCase();
const favorites=()=>Array.isArray(prefs.favorites)?prefs.favorites.filter(x=>allowed.has(x)):[];
function renderFavorites(){const root=el('px-favorites');root.replaceChildren();for(const url of favorites()){const a=make('a',allowed.get(url));a.href=url;root.append(a)}el('px-favorite').disabled=!allowed.has(location.pathname);el('px-favorite').textContent=favorites().includes(location.pathname)?'Retirer le favori':'Ajouter aux favoris'}
el('px-favorite').onclick=()=>{const a=favorites(),p=location.pathname;if(!allowed.has(p))return;prefs.favorites=a.includes(p)?a.filter(x=>x!==p):[...a,p];save();renderFavorites()};renderFavorites();
function density(){document.body.classList.toggle('px-compact',!!prefs.compact);el('px-density').textContent=prefs.compact?'Mode confort':'Mode compact'}el('px-density').onclick=()=>{prefs.compact=!prefs.compact;save();density()};density();
function render(){const root=el('px-results'),s=normalize(q.value.trim());root.replaceChildren();if(!s)return;
for(const p of links.filter(x=>normalize(x.name).includes(s)).slice(0,8)){const a=make('a',p.name);a.href=p.url;root.append(a)}
for(const p of players.filter(x=>normalize([x.name,x.tag,x.hdv,x.role].join(' ')).includes(s)).slice(0,12)){const card=make('article','');card.className='px-player';const a=make('a',p.name);a.href='/player/'+encodeURIComponent(p.tag.replace(/^#/,''));
const info=make('small','HDV '+(p.hdv??'—')+' · '+({leader:'Chef',coLeader:'Chef adjoint',admin:'Aîné',member:'Membre'}[p.role]||p.role));const b=make('button','Copier le tag');b.type='button';b.onclick=async()=>{try{await navigator.clipboard.writeText(p.tag);b.textContent='Copié'}catch{b.textContent=p.tag}};card.append(a,info,b);root.append(card)}
if(pending)root.append(make('small','Chargement des joueurs…'));else if(!loaded)root.append(make('small','Joueurs indisponibles, réessayez.'));else if(!root.children.length)root.append(make('small','Aucun résultat.'))}
async function load(){if(loaded||pending)return;pending=true;render();try{const r=await fetch('/premium-players',{cache:'no-store'});if(!r.ok)throw Error();const d=await r.json();players=d.players;loaded=true}catch{}finally{pending=false;render()}}
q.addEventListener('input',()=>{render();if(q.value.trim())load()});q.addEventListener('keydown',e=>{if(e.key==='Escape'){q.value='';render()}});
const table=el('heroTable');if(table){const root=el('px-columns'),heads=[...table.querySelectorAll('thead th')];function columns(){const hidden=Array.isArray(prefs.columns)?prefs.columns:[];for(const row of table.rows)for(let i=1;i<row.cells.length;i++)row.cells[i].classList.toggle('px-hidden',hidden.includes(i))}
heads.forEach((h,i)=>{if(!i)return;const l=make('label',''),b=make('input','');b.type='checkbox';b.checked=!(prefs.columns||[]).includes(i);b.onchange=()=>{const a=Array.isArray(prefs.columns)?prefs.columns:[];prefs.columns=b.checked?a.filter(x=>x!==i):[...new Set([...a,i])];save();columns()};l.append(b,document.createTextNode(h.textContent.trim()));root.append(l)});columns();new MutationObserver(columns).observe(table,{childList:true,subtree:true});
for(const id of ['heroSearch','v8role','v8dev']){const n=el(id);if(!n)continue;if(typeof prefs[id]==='string'){n.value=prefs[id];n.dispatchEvent(new Event(n.tagName==='SELECT'?'change':'input',{bubbles:true}))}n.addEventListener(n.tagName==='SELECT'?'change':'input',()=>{prefs[id]=n.value;save()})}
}else{el('px-columns').closest('details').hidden=true}
})();