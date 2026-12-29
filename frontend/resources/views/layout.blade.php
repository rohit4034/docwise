<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>@yield('title', 'Docwise — documents that answer for themselves')</title>
<style>
:root{--bg:#faf9f6;--surface:#fff;--text:#1d1a15;--muted:#6f6a5e;--border:#e7e1d5;--accent:#8a5a2b;--accent-soft:#f3e9da;--danger:#b3261e;--ok:#2e7d32;--radius:14px}
@media(prefers-color-scheme:dark){:root{--bg:#151310;--surface:#1f1c16;--text:#f0eadd;--muted:#a89f8d;--border:#373126;--accent:#d9a05b;--accent-soft:#2c2417;--danger:#f28b82;--ok:#81c995}}
*{box-sizing:border-box}body{margin:0;font-family:-apple-system,'Segoe UI',Roboto,Helvetica,Arial,sans-serif;background:var(--bg);color:var(--text);line-height:1.55;font-size:15.5px}
h1,h2,h3,.serif{font-family:Georgia,'Times New Roman',serif;font-weight:500}
.wrap{max-width:920px;margin:0 auto;padding:28px 20px 80px}
nav{display:flex;align-items:center;gap:14px 18px;padding:16px 20px;max-width:920px;margin:0 auto;flex-wrap:wrap}
nav .brand{font-family:Georgia,serif;font-size:21px;color:var(--text);text-decoration:none}
nav .spacer{flex:1}nav a{color:var(--muted);text-decoration:none;font-size:14.5px}nav a:hover{color:var(--accent)}
.card{background:var(--surface);border:1px solid var(--border);border-radius:var(--radius);padding:22px;margin-bottom:18px}
.card h2{font-size:17px;margin:0 0 12px;font-weight:600;font-family:inherit}
input[type=text],input[type=email],input[type=password],input[type=number],input[type=url],select,textarea{width:100%;padding:11px 13px;border:1px solid var(--border);border-radius:9px;background:var(--bg);color:var(--text);font:inherit;margin-bottom:10px}
input[type=file]{margin-bottom:10px;max-width:100%}
label.check{display:flex;align-items:center;gap:8px;font-size:14px;margin:4px 0 10px;cursor:pointer}
label.field{display:block;font-size:13.5px;color:var(--muted);margin-bottom:4px}
details{margin-top:10px}details summary{cursor:pointer;color:var(--accent);font-size:14px;padding:4px 0}
details .panel{border-top:1px solid var(--border);margin-top:8px;padding-top:12px}
.inline-form{display:flex;gap:8px;flex-wrap:wrap;align-items:flex-start}
.inline-form input,.inline-form select{width:auto;flex:1;min-width:180px;margin-bottom:0}
.tablewrap{overflow-x:auto;-webkit-overflow-scrolling:touch}
code{background:var(--accent-soft);border-radius:6px;padding:2px 7px;font-size:13.5px;word-break:break-all}
.suggested{display:flex;gap:8px;flex-wrap:wrap;margin-top:8px}
.suggested button{padding:6px 12px;font-size:13px;text-align:left}
.summary{white-space:pre-wrap;margin:10px 0 4px}
@media(max-width:640px){nav .meta{display:none}}
button,.btn{background:var(--accent);color:#fff;border:0;padding:10px 20px;border-radius:9px;font:inherit;cursor:pointer;text-decoration:none;display:inline-block;font-size:14.5px}
button.ghost,.btn.ghost{background:transparent;color:var(--accent);border:1px solid var(--border)}
button.danger{background:transparent;color:var(--danger);border:1px solid var(--border)}
button:disabled{opacity:.55;cursor:wait}
.meta{color:var(--muted);font-size:13.5px}.answer{white-space:pre-wrap}
.badge{display:inline-block;background:var(--accent-soft);color:var(--accent);border-radius:999px;padding:2px 10px;font-size:12.5px;margin:2px 4px 2px 0}
.badge.role{text-transform:capitalize}
.flash{border-radius:10px;padding:12px 16px;margin-bottom:16px;font-size:14.5px}
.flash.error{background:#fdecea;color:var(--danger);border:1px solid var(--danger)}
.flash.success{background:#e8f5e9;color:var(--ok);border:1px solid var(--ok)}
@media(prefers-color-scheme:dark){.flash.error{background:#2c1715}.flash.success{background:#16241a}}
.docgrid{display:grid;grid-template-columns:repeat(auto-fill,minmax(260px,1fr));gap:14px}
.doccard{border:1px solid var(--border);border-radius:12px;padding:16px;background:var(--bg)}
.doccard h3{margin:0 0 4px;font-size:16px;word-break:break-word}
.doccard .actions{display:flex;gap:8px;flex-wrap:wrap;margin-top:12px}
.doccard .actions button{padding:7px 13px;font-size:13.5px}
.status{display:inline-flex;align-items:center;gap:7px;font-size:13px;color:var(--muted)}
.spinner{width:14px;height:14px;border:2px solid var(--border);border-top-color:var(--accent);border-radius:50%;animation:spin .8s linear infinite}
@keyframes spin{to{transform:rotate(360deg)}}
.progress{height:6px;background:var(--border);border-radius:999px;overflow:hidden;margin-top:10px}
.progress>div{height:100%;width:40%;background:var(--accent);border-radius:999px;animation:slide 1.2s ease-in-out infinite}
@keyframes slide{0%{transform:translateX(-100%)}100%{transform:translateX(280%)}}
table{width:100%;border-collapse:collapse;font-size:14px}td,th{text-align:left;padding:7px 6px;border-top:1px solid var(--border)}
a{color:var(--accent)}.abstain{color:var(--muted);font-style:italic}
.hero{padding:56px 0 30px}.hero h1{font-size:40px;line-height:1.15;margin:0 0 16px;max-width:640px}
.hero p{color:var(--muted);font-size:17px;max-width:600px;margin:0 0 26px}
.grid3{display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:14px;margin:18px 0}
.step{border:1px solid var(--border);border-radius:12px;padding:18px;background:var(--surface)}
.step .n{color:var(--accent);font-family:Georgia,serif;font-size:20px}
.stats{display:flex;gap:28px;flex-wrap:wrap;margin:22px 0}.stats b{font-family:Georgia,serif;font-size:26px;display:block;font-weight:500}
footer{color:var(--muted);font-size:13.5px;padding:30px 20px;max-width:920px;margin:0 auto;border-top:1px solid var(--border)}
@media(max-width:640px){.hero h1{font-size:31px}.wrap{padding:18px 14px 60px}}
</style>
</head>
<body>
<nav>
  <a class="brand" href="/">Docwise</a>
  <span class="spacer"></span>
  @isset($user)
    @if($user)
      <span class="meta">{{ $user['email'] }}</span>
      <span class="badge role">{{ str_replace('_',' ',$user['role']) }}</span>
      <a href="/app">Documents</a>
      <a href="/analytics">Analytics</a>
      <a href="/evals">Evals</a>
      <a href="/audit">Audit</a>
      <a href="/platform">Platform</a>
      @if(in_array('users.manage', $user['permissions'] ?? []))<a href="/admin/users">Users</a>@endif
      <form method="POST" action="/logout" style="display:inline">@csrf<button class="ghost" type="submit">Log out</button></form>
    @else
      <a href="/login">Log in</a><a class="btn" href="/signup">Create account</a>
    @endif
  @else
    <a href="/login">Log in</a><a class="btn" href="/signup">Create account</a>
  @endisset
</nav>
<div class="wrap">
@if(session('error'))<div class="flash error">{{ session('error') }}</div>@endif
@if(session('success'))<div class="flash success">{{ session('success') }}</div>@endif
@if($errors->any())<div class="flash error">{{ $errors->first() }}</div>@endif
@yield('content')
</div>
<footer>Docwise — verified citations, tenant isolation, evals before opinions.</footer>
@yield('scripts')
</body></html>
