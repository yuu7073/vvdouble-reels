# 開頭動畫

Cowork 畫板（.dc.html）→ 無頭 Chromium 逐格擷取透明 PNG → ProRes 4444（帶 alpha）.mov。

```
cd openings && npm i
node render.js src out 01=01.dc.html 07=07.dc.html ...
ffmpeg -framerate 30 -i out/01/f%04d.png -c:v prores_ks -profile:v 4444 -pix_fmt yuva444p10le 開頭01.mov
```

成品上傳到 GitHub Release（tag `openings`），工具啟動時會自動把缺的下載到 `官網部門\開頭動畫`。

## Vol.2（131–260）要注意的事

- 這批畫板用了 Vivian 電腦上的 Windows 字型（Baskerville Old Face、Bodoni MT、Edwardian Script ITC、Cooper Black、Kunstler Script…），畫板裡是 `@font-face{src:url(/_blob/<id>)}`。
  字型檔有授權，**不放進 repo**（`.gitignore` 擋掉 `winfonts/`）。渲染前要把畫板附件抓下來放到 `openings/winfonts/<blobid>.ttf`，`render.js` 會自動對上；缺的會在 log 印「缺附件」。
- 所以 Vol.2 是在本機渲好直接上傳到 Release `openings`，GitHub Actions 不渲這批（commit 訊息帶 `[render skip]` 可以整個跳過）。
- 貼圖、塗鴉、模特佔位圖放在 `emoji/<blobid>.png|.jpg`（這些可以進 repo）。
- 畫板 167 在畫板上本來就是壞的（只剩「i keep」一個片段，沒有根節點），沒有渲，要在畫板上重做。
- 232 的演職員表捲動視窗原本只在畫面中段、文字會被硬切，`render.js` 的 `FIX['232']` 改成整個畫面高度捲過去。
- `bash encode.sh 131 132 …` 只做編碼（畫格已經在 `out/` 時用，不重渲）。
