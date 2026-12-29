@extends('layout')
@section('content')
<section class="hero">
  <h1>Documents that answer for themselves.</h1>
  <p>Upload a deck, report or data room. Viewers ask questions and get answers with verified page citations — unsupported claims are dropped, never invented. You see who is actually engaged.</p>
  @if($user ?? null)
    <a class="btn" href="/app">Open your documents</a>
  @else
    <a class="btn" href="/signup">Create free account</a>
    <a class="btn ghost" href="/login">Log in</a>
  @endif
  <div class="stats">
    <div><b>1.00</b><span class="meta">answer accuracy (74-question golden set)</span></div>
    <div><b>4/4</b><span class="meta">cross-tenant bait questions blocked</span></div>
    <div><b>108</b><span class="meta">automated tests, incl. tenant isolation</span></div>
  </div>
</section>

<h2 class="serif">How it works</h2>
<div class="grid3">
  <div class="step"><div class="n">1</div><h3>Upload</h3><p class="meta">PDF, TXT or MD. Pages keep their provenance; chunks never cross a page, so citations are page-accurate by construction.</p></div>
  <div class="step"><div class="n">2</div><h3>Share &amp; ask</h3><p class="meta">Send a share link. Viewers ask in plain language; every answer sentence must resolve to a real page or it is dropped.</p></div>
  <div class="step"><div class="n">3</div><h3>See intent</h3><p class="meta">Views, time, revisits and forwards rank who is serious — follow up with the engaged, not everyone.</p></div>
</div>

<h2 class="serif">Who it's for</h2>
<div class="grid3">
  <div class="step"><h3>Founders fundraising</h3><p class="meta">Your deck answers investor questions at 2 AM, with the exact page behind every number.</p></div>
  <div class="step"><h3>M&amp;A &amp; data rooms</h3><p class="meta">Buyers interrogate the CIM themselves; tenant isolation keeps every room sealed.</p></div>
  <div class="step"><h3>Sales &amp; consultants</h3><p class="meta">Stop flying blind after sending the proposal. Know who read it, asked, and came back.</p></div>
</div>

<div class="card">
  <h2>Trust, measured</h2>
  <p class="meta">Citation verification drops any sentence that does not resolve to the same tenant's chunk with its numbers present. A hand-labelled eval set — including unanswerable and cross-tenant bait questions — gates every change: answer accuracy 1.00 on that synthetic set, retrieval recall@5 1.00, cross-tenant bait 4/4, wrong-entity 6/6 and prompt-injection 4/4 blocked by ingest quarantine plus entity/coverage guards — with the full report published in the eval dashboard, not hidden. Costs and latency are tracked per document and per question.</p>
  <a class="btn" href="{{ ($user ?? null) ? '/app' : '/signup' }}">Try it with your document</a>
</div>
@endsection
