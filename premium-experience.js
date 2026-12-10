(()=>{'use strict';
const q=document.getElementById('px-query');if(!q)return;
const el=id=>document.getElementById(id),make=(tag,text)=>{const n=document.createElement(tag);n.textContent=text;return n};
const key='wt-premium:'+ (document.querySelector('#wtm-main-nav')?.dataset.account||'chef').toLowerCase();
let prefs={};try{prefs=JSON.parse(localStorage.getItem(key)||'{}')||{}}catch{}
const save=()=>{try{localStorage.setItem(key,JSON.stringify(prefs))}catch{}};
const links=[...document.querySelectorAll('#wtm-main-nav a')].filter(a=>a.getAttribute('href')!='/logout').map(a=>({url:a.getAttribute('href'),name:a.textContent.trim()}));
const allowed=new Map(links.map(a=>[a.url,a.name]));let players=[],loaded=false,pending=false;
const normalize=s=>String(s??'').normalize('NFD').replace(/[\u0300-\u036f]/g,'').toLowerCase();
const playerFavorites=()=>Array.isArray(prefs.players)?prefs.players.filter(x=>typeof x==='string'&&/^[0289PYLQGRJCUV]+$/i.test(x)):[];
const favorites=()=>Array.isArray(prefs.favorites)?prefs.favorites.filter(x=>allowed.has(x)):[];
function renderFavorites(){const root=el('px-favorites');root.replaceChildren();for(const url of favorites()){const a=make('a',allowed.get(url));a.href=url;root.append(a)}for(const tag of playerFavorites()){const p=players.find(x=>x.tag.replace(/^#/,'')===tag);const a=make('a','★ '+(p?p.name:'#'+tag));a.href='/player/'+encodeURIComponent(tag);root.append(a)}el('px-favorite').disabled=!allowed.has(location.pathname);el('px-favorite').textContent=favorites().includes(location.pathname)?'Retirer le favori':'Ajouter aux favoris'}
el('px-favorite').onclick=()=>{const a=favorites(),p=location.pathname;if(!allowed.has(p))return;prefs.favorites=a.includes(p)?a.filter(x=>x!==p):[...a,p];save();renderFavorites()};renderFavorites();
function density(){document.body.classList.toggle('px-compact',!!prefs.compact);el('px-density').textContent=prefs.compact?'Mode confort':'Mode compact'}el('px-density').onclick=()=>{prefs.compact=!prefs.compact;save();density()};density();
function render(){const root=el('px-results'),s=normalize(q.value.trim());root.replaceChildren();if(!s)return;
for(const p of links.filter(x=>normalize(x.name).includes(s)).slice(0,8)){const a=make('a',p.name);a.href=p.url;root.append(a)}
for(const p of players.filter(x=>normalize([x.name,x.tag,x.hdv,x.role].join(' ')).includes(s)).slice(0,12)){const card=make('article','');card.className='px-player';const a=make('a',p.name);a.href='/player/'+encodeURIComponent(p.tag.replace(/^#/,''));
const info=make('small','HDV '+(p.hdv??'—')+' · '+({leader:'Chef',coLeader:'Chef adjoint',admin:'Aîné',member:'Membre'}[p.role]||p.role));const b=make('button','Copier le tag');b.type='button';b.onclick=async()=>{try{await navigator.clipboard.writeText(p.tag);b.textContent='Copié'}catch{b.textContent=p.tag}};const tag=p.tag.replace(/^#/,'');const star=make('button',playerFavorites().includes(tag)?'★ Favori':'☆ Favori');star.type='button';star.setAttribute('aria-pressed',String(playerFavorites().includes(tag)));star.onclick=()=>{const old=playerFavorites();prefs.players=old.includes(tag)?old.filter(x=>x!==tag):[...old,tag];save();renderFavorites();render()};card.append(a,info,b,star);root.append(card)}
if(pending)root.append(make('small','Chargement des joueurs…'));else if(!loaded)root.append(make('small','Joueurs indisponibles, réessayez.'));else if(!root.children.length)root.append(make('small','Aucun résultat.'))}
async function load(){if(loaded||pending)return;pending=true;el('px-results').setAttribute('aria-busy','true');render();try{const r=await fetch('/premium-players',{cache:'no-store'});if(!r.ok)throw Error();const d=await r.json();players=Array.isArray(d.players)?d.players:[];loaded=true;renderFavorites()}catch{}finally{pending=false;el('px-results').setAttribute('aria-busy','false');render()}}
q.addEventListener('input',()=>{render();if(q.value.trim())load()});q.addEventListener('keydown',e=>{if(e.key==='Escape'){q.value='';render()}});
if(playerFavorites().length)load();
const table=el('heroTable');if(table){const root=el('px-columns'),heads=[...table.querySelectorAll('thead th')];function columns(){const hidden=Array.isArray(prefs.columns)?prefs.columns:[];for(const row of table.rows)for(let i=1;i<row.cells.length;i++)row.cells[i].classList.toggle('px-hidden',hidden.includes(i))}
heads.forEach((h,i)=>{if(!i)return;const l=make('label',''),b=make('input','');b.type='checkbox';b.checked=!(prefs.columns||[]).includes(i);b.onchange=()=>{const a=Array.isArray(prefs.columns)?prefs.columns:[];prefs.columns=b.checked?a.filter(x=>x!==i):[...new Set([...a,i])];save();columns()};l.append(b,document.createTextNode(h.textContent.trim()));root.append(l)});columns();new MutationObserver(columns).observe(table,{childList:true,subtree:true});
for(const id of ['heroSearch','v8role','v8dev']){const n=el(id);if(!n)continue;if(typeof prefs[id]==='string'){n.value=prefs[id];n.dispatchEvent(new Event(n.tagName==='SELECT'?'change':'input',{bubbles:true}))}n.addEventListener(n.tagName==='SELECT'?'change':'input',()=>{prefs[id]=n.value;save()})}
}else{el('px-columns').closest('details').hidden=true}
const tips={'Développement moyen':'Pourcentage moyen des niveaux de héros selon le barème HDV disponible.','Héros MAX':'Nombre de héros au niveau maximal de leur HDV.','Niveaux manquants':'Somme des niveaux de héros restant à améliorer.','MAX %':'Part des niveaux de héros atteints selon le barème HDV.'};
for (const label of document.querySelectorAll('.v8cards small,.hero-table th button')) {
  const explanation = tips[label.textContent.replace('↕', '').trim()];
  if (!explanation) continue;
  if (label.matches('button')) {
    label.title = explanation;
    label.setAttribute('aria-description', explanation);
    continue;
  }
  const detail = document.createElement('details');
  detail.className = 'v28-tip';
  const trigger = document.createElement('summary');
  trigger.textContent = label.textContent;
  const body = make('small', explanation);
  detail.append(trigger, body);
  label.replaceWith(detail);
}
const notify=el('notify-state');if(notify){const items=[...document.querySelectorAll('.notify-item')],summary=make('p','');summary.className='px-notify-summary';summary.setAttribute('aria-live','polite');notify.after(summary);function count(){summary.textContent=items.filter(n=>!n.hidden).length+' notification(s) affichée(s)'}for(const id of ['notify-q','notify-cat','notify-state']){const n=el(id);n.addEventListener('input',count)}count()}
for(const t of document.querySelectorAll('main table')){if(t.id==='heroTable')continue;if(t.tHead)t.classList.add('px-sticky');const parent=t.parentElement;if(parent&&parent.children.length===1)parent.classList.add('px-scroll')}
})();
;(()=>{
 const home=document.querySelector('#war-pick'), planner=document.querySelector('#composition[data-owner]');
 if(!home&&!planner)return;
 const key='warsteam:war-picks:'+ (home||planner).dataset.owner.toLowerCase();
 function read(){try{const list=JSON.parse(localStorage.getItem(key)||'[]');return new Set(Array.isArray(list)?list.filter(x=>typeof x==='string'):[])}catch{return new Set()}}
 let picks=read();
 if(planner){if(new URLSearchParams(location.search).get('selection')!=='1')return;
 function review(){picks=read();let shown=0;for(const row of planner.querySelectorAll('[data-candidate]')){row.hidden=!picks.has(row.dataset.candidate);if(!row.hidden)shown++}document.querySelector('#pick-summary').textContent=shown+' joueur(s) de ta sélection dans l’effectif affiché.'}
 review();addEventListener('pageshow',review);addEventListener('storage',review);return}
 let editing=location.hash==='#war-pick';
 const get=id=>document.getElementById(id);
 function render(){get('pick-toggle').textContent=editing?'Terminer la sélection':'Préparer une guerre';get('pick-toggle').setAttribute('aria-expanded',String(editing));get('pick-tools').hidden=!editing;get('pick-count').textContent=picks.size+' joueur'+(picks.size>1?'s sélectionnés':' sélectionné');get('pick-review').hidden=!picks.size;get('pick-clear').hidden=!picks.size;for(const box of document.querySelectorAll('#heroTable .pick-player')){box.hidden=!editing;box.checked=picks.has(box.value)}}
 function save(){try{localStorage.setItem(key,JSON.stringify([...picks]));render()}catch{picks=read();render();get('pick-count').textContent='Autorise le stockage local pour conserver ta sélection.'}}
 get('pick-toggle').onclick=()=>{editing=!editing;render()};get('pick-clear').onclick=()=>{picks.clear();save()};get('heroTable').addEventListener('change',e=>{if(!e.target.matches('.pick-player'))return;picks=read();if(e.target.checked)picks.add(e.target.value);else picks.delete(e.target.value);save()});document.addEventListener('war-roster-updated',render);addEventListener('storage',()=>{picks=read();render()});render();
})();
