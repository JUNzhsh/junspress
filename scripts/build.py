#!/usr/bin/env python3
"""读取 data/articles.json，生成自包含的简约中文网页 index.html。"""
from __future__ import annotations

import datetime as dt
import html
import json
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data", "articles.json")
OUT = os.path.join(ROOT, "index.html")

TPL = r'''<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>JUN's Press · 潮流与文化观察</title>
<style>
:root{
  --bg:#F2F0EC; --paper:#FAF9F6; --ink:#1C1B1A; --muted:#87837D;
  --line:#DCD8D1; --pink:#D9678A; --pink-soft:#F6E6EC;
}
*{box-sizing:border-box}
html{scroll-behavior:smooth}
body{margin:0;background:var(--bg);color:var(--ink);
  font-family:Futura,"Avenir Next","Helvetica Neue","PingFang SC","Hiragino Sans GB","Microsoft YaHei",sans-serif;
  -webkit-font-smoothing:antialiased}
.wrap{max-width:1440px;margin:0 auto;padding:0 40px}
.top{border-bottom:1px solid var(--line);padding:34px 0 26px}
.eyebrow{display:flex;align-items:center;gap:12px;font-size:11px;letter-spacing:.22em;color:var(--muted);text-transform:uppercase}
.eyebrow i{display:block;width:26px;height:1px;background:var(--pink)}
h1{margin:22px 0 12px;font-size:clamp(44px,6.2vw,88px);line-height:.98;letter-spacing:-.045em;font-weight:500}
.lede{display:flex;flex-wrap:wrap;gap:8px 28px;align-items:baseline;font-size:13px;color:var(--muted);letter-spacing:.02em}
.lede strong{color:var(--ink);font-weight:500}
.bar{display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;gap:18px;padding:22px 0 26px;border-bottom:1px solid var(--line)}
.filters{display:flex;flex-wrap:wrap;gap:8px}
.filters button{appearance:none;border:1px solid var(--line);background:transparent;color:var(--muted);
  font:inherit;font-size:12px;letter-spacing:.05em;padding:8px 15px;cursor:pointer;transition:.18s}
.filters button:hover{border-color:var(--ink);color:var(--ink)}
.filters button.on{background:var(--ink);border-color:var(--ink);color:var(--bg)}
.hint{font-size:11px;color:var(--muted);letter-spacing:.08em}
.grid{display:grid;grid-template-columns:repeat(3,1fr);gap:44px 28px;padding:40px 0 70px}
.card{display:none;flex-direction:column;min-width:0}
.card.show{display:flex}
.meta{display:flex;align-items:center;gap:10px;font-size:10px;letter-spacing:.14em;text-transform:uppercase;color:var(--muted);margin-bottom:11px}
.meta b{color:var(--pink);font-weight:500}
.meta span{width:1px;height:10px;background:var(--line)}
.card h2{margin:0 0 16px;font-size:20px;line-height:1.38;letter-spacing:-.02em;font-weight:500}
.carousel{position:relative;aspect-ratio:16/10;background:#E8E5DF;overflow:hidden;margin-bottom:16px}
.carousel img{position:absolute;inset:0;width:100%;height:100%;object-fit:cover;opacity:0;transition:opacity .45s ease;cursor:zoom-in}
.carousel img.active{opacity:1}
.carousel button{position:absolute;top:50%;transform:translateY(-50%);width:34px;height:42px;border:0;
  background:rgba(250,249,246,.9);color:var(--ink);font-size:17px;line-height:1;cursor:pointer;
  opacity:0;transition:opacity .2s;z-index:2}
.carousel:hover button,.carousel button:focus-visible{opacity:1}
.carousel .prev{left:0}.carousel .next{right:0}
.dots{position:absolute;left:0;right:0;bottom:10px;display:flex;justify-content:center;gap:6px;z-index:2}
.dots i{width:5px;height:5px;background:rgba(250,249,246,.55);display:block;cursor:pointer}
.dots i.on{background:var(--pink)}
.count{position:absolute;right:10px;top:9px;z-index:2;font-size:10px;letter-spacing:.1em;
  color:var(--ink);background:rgba(250,249,246,.86);padding:3px 7px}
.summary{margin:0 0 18px;font-size:13px;line-height:1.85;color:#5C5852;letter-spacing:.01em;
  display:-webkit-box;-webkit-line-clamp:8;-webkit-box-orient:vertical;overflow:hidden}
.more{margin-top:auto;display:inline-flex;align-items:center;gap:8px;align-self:flex-start;
  font-size:11px;letter-spacing:.1em;text-decoration:none;color:var(--ink);border-bottom:1px solid var(--pink);padding-bottom:4px}
.more:hover{color:var(--pink)}
.empty{display:none;padding:90px 0;text-align:center;color:var(--muted);font-size:14px}
.pager{display:none;justify-content:center;align-items:center;gap:16px;padding:6px 0 64px}
.pager.on{display:flex}
.pager button{appearance:none;border:1px solid var(--line);background:transparent;color:var(--ink);
  font:inherit;font-size:12px;letter-spacing:.08em;padding:9px 18px;cursor:pointer;transition:.18s}
.pager button:hover:not(:disabled){border-color:var(--ink)}
.pager button:disabled{opacity:.35;cursor:default}
.pager .pg-label{font-size:12px;letter-spacing:.14em;color:var(--muted)}
.lightbox{position:fixed;inset:0;z-index:99;display:none;align-items:center;justify-content:center;
  background:rgba(28,27,26,.9);padding:4vh 4vw;cursor:zoom-out}
.lightbox.on{display:flex}
.lightbox img{max-width:100%;max-height:92vh;width:auto;height:auto;object-fit:contain;cursor:default;
  box-shadow:0 20px 80px rgba(0,0,0,.35)}
.lightbox .close{position:absolute;top:2vh;right:2vw;width:42px;height:42px;display:flex;align-items:center;justify-content:center;
  color:var(--paper);font-size:26px;line-height:1;border:1px solid rgba(250,249,246,.35);
  background:rgba(250,249,246,.12);cursor:pointer;font-family:inherit;z-index:2}
.lightbox .lb-nav{position:absolute;top:50%;transform:translateY(-50%);width:52px;height:72px;
  border:1px solid rgba(250,249,246,.35);background:rgba(250,249,246,.16);color:var(--paper);
  font-size:26px;line-height:1;cursor:pointer;font-family:inherit;transition:background .18s;z-index:2}
.lightbox .lb-nav:hover{background:rgba(250,249,246,.34)}
.lightbox .lb-prev{left:2vw}.lightbox .lb-next{right:2vw}
.lightbox .lb-count{position:absolute;left:50%;bottom:3vh;transform:translateX(-50%);
  color:var(--paper);font-size:11px;letter-spacing:.14em}
footer{border-top:1px solid var(--line);padding:26px 0 44px;display:flex;flex-wrap:wrap;justify-content:space-between;gap:10px;
  font-size:11px;color:var(--muted);letter-spacing:.05em}
@media(max-width:1080px){.grid{grid-template-columns:repeat(2,1fr)}}
@media(max-width:680px){
  .wrap{padding:0 18px}.grid{grid-template-columns:1fr;gap:36px;padding-top:28px}
  h1{margin-top:16px}.carousel button{opacity:1;width:30px;height:38px}
  .lede{font-size:12px}
}
</style>
</head>
<body>
<div class="wrap">
  <header class="top">
    <div class="eyebrow"><i></i>STUDIO DIGEST</div>
    <h1>JUN's Press</h1>
    <div class="lede">
      <span><strong>__COUNT__</strong> 篇内容</span>
      <span>覆盖 <strong>__RANGE__</strong></span>
      <span>来自 <strong>__SOURCECOUNT__</strong> 个信源</span>
      <span>编译于 __GENERATED__</span>
    </div>
  </header>
  <div class="bar">
    <div class="filters" id="filters"></div>
    <div class="hint">图片可左右切换 · 放大后仍可翻页 · 点击画面外关闭</div>
  </div>
  <main class="grid" id="grid"></main>
  <div class="empty" id="empty">本期没有更新。</div>
  <nav class="pager" id="pager" aria-label="分页">
    <button id="pgPrev" aria-label="上一页">← 上一页</button>
    <span class="pg-label" id="pgLabel"></span>
    <button id="pgNext" aria-label="下一页">下一页 →</button>
  </nav>
  <div class="lightbox" id="lightbox" role="dialog" aria-modal="true" aria-label="图片预览">
    <button class="close" aria-label="关闭">×</button>
    <img id="lightboxImg" alt="">
    <button class="lb-nav lb-prev" id="lbPrev" aria-label="上一张">←</button>
    <button class="lb-nav lb-next" id="lbNext" aria-label="下一张">→</button>
    <span class="lb-count" id="lbCount"></span>
  </div>
  <footer>
    <span>内容经翻译与摘要处理，版权归原始媒体所有</span>
    <span>每 5 天自动更新</span>
  </footer>
</div>
<script>
const DATA = __DATA__;
const SOURCES = [{key:'all',label:'全部'}].concat(
  [...new Map(DATA.articles.map(a=>[a.source,a.sourceName])).entries()]
    .map(([key,label])=>({key,label}))
);
const grid = document.getElementById('grid');
const filters = document.getElementById('filters');
const pager = document.getElementById('pager');
const pgPrev = document.getElementById('pgPrev');
const pgNext = document.getElementById('pgNext');
const pgLabel = document.getElementById('pgLabel');
let current = 'all';
let pageNum = 1;
const PER_PAGE = 90;
let cardEls = [];

const lightbox = document.getElementById('lightbox');
const lightboxImg = document.getElementById('lightboxImg');
const lbPrev = document.getElementById('lbPrev');
const lbNext = document.getElementById('lbNext');
const lbCount = document.getElementById('lbCount');
let lbUrls = [], lbAlt = '', lbIdx = 0;

function carUrls(car){ return JSON.parse(decodeURIComponent(car.dataset.imgs)); }
function renderLightbox(){
  lightboxImg.src = lbUrls[lbIdx]; lightboxImg.alt = lbAlt;
  lbCount.textContent = (lbIdx + 1) + ' / ' + lbUrls.length;
  const multi = lbUrls.length > 1;
  lbPrev.style.display = lbNext.style.display = multi ? 'block' : 'none';
}
function openLightbox(car, idx){
  lbUrls = carUrls(car); lbAlt = car.dataset.alt; lbIdx = idx;
  renderLightbox();
  lightbox.classList.add('on'); document.body.style.overflow = 'hidden';
}
function slideLightbox(n){
  if(lbUrls.length < 2) return;
  lbIdx = (lbIdx + n + lbUrls.length) % lbUrls.length;
  renderLightbox();
}
function closeLightbox(){
  lightbox.classList.remove('on'); lightboxImg.removeAttribute('src');
  lbUrls = []; document.body.style.overflow = '';
}
lbPrev.addEventListener('click',()=>slideLightbox(-1));
lbNext.addEventListener('click',()=>slideLightbox(1));
lightbox.addEventListener('click', e=>{
  if(e.target === lightbox || e.target.classList.contains('close')) closeLightbox();
});
document.addEventListener('keydown', e=>{
  if(!lightbox.classList.contains('on')) return;
  if(e.key === 'Escape') closeLightbox();
  else if(e.key === 'ArrowLeft') slideLightbox(-1);
  else if(e.key === 'ArrowRight') slideLightbox(1);
});

function getImg(car, i){
  const hit = [...car.querySelectorAll('img')].find(x=>Number(x.dataset.idx)===i);
  if(hit) return hit;
  const im = document.createElement('img');
  im.src = carUrls(car)[i]; im.alt = car.dataset.alt; im.loading = 'lazy';
  im.dataset.idx = i;
  im.addEventListener('click',()=>openLightbox(car,i));
  car.insertBefore(im, car.querySelector('.prev') || car.querySelector('.dots') || null);
  return im;
}
function slideCard(el, n){
  const urls = carUrls(el);
  if(urls.length < 2) return;
  const active = Number(el.dataset.active || 0);
  const next = (active + n + urls.length) % urls.length;
  if(active === next) return;
  [...el.querySelectorAll('img')].forEach(x=>x.classList.remove('active'));
  getImg(el, next).classList.add('active');
  el.dataset.active = next;
  el.querySelectorAll('.dots i').forEach((d,i)=>d.classList.toggle('on', i===next));
  el.querySelector('.count').textContent = (next+1)+' / '+urls.length;
}

DATA.articles.forEach(a=>{
  const card = document.createElement('article');
  card.className = 'card';
  card.dataset.source = a.source;
  const date = new Date(a.date).toLocaleDateString('zh-CN',{month:'2-digit',day:'2-digit'});
  const imgs = a.images || [];
  const alt = a.title.replace(/"/g,'&quot;');
  const dots = imgs.length>1 ? `<div class="dots">${imgs.map((_,i)=>`<i class="${i?'':'on'}"></i>`).join('')}</div>` : '';
  const arrows = imgs.length>1 ? `<button class="prev" aria-label="上一张">‹</button><button class="next" aria-label="下一张">›</button><span class="count">1 / ${imgs.length}</span>` : '';
  const first = imgs.length ? `<img src="${imgs[0]}" alt="${alt}" loading="lazy" data-idx="0" class="active">` : '';
  card.innerHTML = `
    <div class="meta"><b>${a.sourceName}</b><span></span>${date}</div>
    <h2>${a.title}</h2>
    <div class="carousel" data-imgs="${encodeURIComponent(JSON.stringify(imgs))}" data-alt="${alt}" data-active="0">${first}${arrows}${dots}</div>
    <p class="summary">${a.summary}</p>
    <a class="more" href="${a.link}" target="_blank" rel="noopener">阅读原文 ↗</a>`;
  const car = card.querySelector('.carousel');
  car.querySelector('img')?.addEventListener('click',()=>openLightbox(car,0));
  car.querySelector('.prev')?.addEventListener('click',()=>slideCard(car,-1));
  car.querySelector('.next')?.addEventListener('click',()=>slideCard(car,1));
  car.querySelectorAll('.dots i').forEach((d,i)=>d.addEventListener('click',()=>{
    const active = Number(car.dataset.active || 0);
    if(active!==i) slideCard(car,i-active);
  }));
  grid.appendChild(card);
  cardEls.push(card);
});

function applyPage(){
  const vis = cardEls.filter(c=> current==='all' || c.dataset.source===current);
  const totalPages = Math.max(1, Math.ceil(vis.length / PER_PAGE));
  if(pageNum > totalPages) pageNum = totalPages;
  if(pageNum < 1) pageNum = 1;
  const start = (pageNum-1) * PER_PAGE;
  cardEls.forEach(c=>c.classList.remove('show'));
  vis.slice(start, start+PER_PAGE).forEach(c=>c.classList.add('show'));
  document.getElementById('empty').style.display = vis.length ? 'none' : 'block';
  const showPager = DATA.articles.length > PER_PAGE && totalPages > 1;
  pager.classList.toggle('on', showPager);
  if(showPager){
    pgLabel.textContent = '第 ' + pageNum + ' / ' + totalPages + ' 页 · 共 ' + vis.length + ' 篇';
    pgPrev.disabled = pageNum <= 1;
    pgNext.disabled = pageNum >= totalPages;
  }
  if(pageNum > 1) window.scrollTo({top:0, behavior:'smooth'});
}
pgPrev.addEventListener('click',()=>{ pageNum--; applyPage(); });
pgNext.addEventListener('click',()=>{ pageNum++; applyPage(); });

SOURCES.forEach(s=>{
  const b=document.createElement('button');
  b.textContent=s.label; b.className=s.key==='all'?'on':'';
  b.onclick=()=>{
    current=s.key;
    pageNum=1;
    filters.querySelectorAll('button').forEach(x=>x.classList.toggle('on',x===b));
    applyPage();
  };
  filters.appendChild(b);
});
applyPage();
</script>
</body>
</html>
'''


def main() -> None:
    with open(DATA, encoding="utf-8") as f:
        data = json.load(f)
    articles = data.get("articles", [])
    articles.sort(key=lambda a: a.get("date", ""), reverse=True)  # 最新在前，第 1 页显示最新
    gen = dt.datetime.fromisoformat(data["generatedAt"]).astimezone(dt.timezone(dt.timedelta(hours=8)))
    dates = sorted(dt.datetime.fromisoformat(a["date"]) for a in articles)
    if dates:
        rng = f"{dates[0].astimezone(dt.timezone(dt.timedelta(hours=8))):%m.%d} — {dates[-1].astimezone(dt.timezone(dt.timedelta(hours=8))):%m.%d}"
    else:
        rng = "—"
    page = (TPL.replace("__DATA__", json.dumps(data, ensure_ascii=False))
               .replace("__COUNT__", str(len(articles)))
               .replace("__RANGE__", rng)
               .replace("__SOURCECOUNT__", str(len({a["source"] for a in articles})))
               .replace("__GENERATED__", f"{gen:%Y.%m.%d}"))
    with open(OUT, "w", encoding="utf-8") as f:
        f.write(page)
    print(f"wrote {OUT} ({len(articles)} articles)")


if __name__ == "__main__":
    main()
