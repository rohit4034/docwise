<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Docwise — documents that answer for themselves</title>
<style>
:root{--bg:#faf9f7;--surface:#fff;--text:#1c1a17;--muted:#6f6a61;--border:#e6e1d8;--accent:#8a5a2b}
@media(prefers-color-scheme:dark){:root{--bg:#16140f;--surface:#201d16;--text:#f0ead d;--text:#f0eadd;--muted:#a89f8d;--border:#373126;--accent:#d9a05b}}
*{box-sizing:border-box}body{margin:0;font-family:Georgia,'Times New Roman',serif;background:var(--bg);color:var(--text);line-height:1.55}
.wrap{max-width:880px;margin:0 auto;padding:48px 20px 80px}
h1{font-size:34px;font-weight:500;margin:0 0 6px}.sub{color:var(--muted);margin:0 0 36px}
.card{background:var(--surface);border:1px solid var(--border);border-radius:14px;padding:22px;margin-bottom:18px}
.card h2{font-size:17px;margin:0 0 12px;font-weight:600}
input[type=text],select{width:100%;padding:11px 13px;border:1px solid var(--border);border-radius:9px;background:var(--bg);color:var(--text);font:inherit;margin-bottom:10px}
button{background:var(--accent);color:#fff;border:0;padding:10px 20px;border-radius:9px;font:inherit;cursor:pointer}
.doc{display:flex;justify-content:space-between;align-items:center;padding:10px 0;border-top:1px solid var(--border)}
.doc:first-of-type{border-top:0}.meta{color:var(--muted);font-size:14px}
.answer{white-space:pre-wrap}.cite{color:var(--accent);font-size:14px}
.abstain{color:var(--muted);font-style:italic}
table{width:100%;border-collapse:collapse;font-size:14px}td,th{text-align:left;padding:6px 4px;border-top:1px solid var(--border)}
a{color:var(--accent)}
</style>
</head>
<body><div class="wrap">
<h1>Docwise</h1>
<p class="sub">Upload a deck or report. Viewers ask questions; answers carry verified page citations — unsupported claims are dropped, never invented. You see who is actually engaged.</p>
@yield('content')
</div></body></html>
