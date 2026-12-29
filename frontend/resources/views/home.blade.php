@extends('layout')
@section('title','Your documents — Docwise')
@section('content')
@if($error ?? null)<div class="flash error">{{ $error }}</div>@endif
@if(in_array('docs.upload', $user['permissions'] ?? []))
<div class="card">
  <h2>Upload a document</h2>
  <form id="uploadForm" method="POST" action="/upload" enctype="multipart/form-data">
    @csrf
    <input type="file" name="file" accept=".pdf,.txt,.md" required>
    <button id="uploadBtn" type="submit">Upload &amp; index</button>
    <div id="uploadProgress" class="progress" hidden><div></div></div>
    <p id="uploadHint" class="meta" hidden>Uploading… indexing runs in the background; status updates below.</p>
  </form>
  @if(session('share'))<p>Share link: <a href="{{ session('share') }}">{{ session('share') }}</a>
    <button class="ghost" type="button" onclick="navigator.clipboard.writeText('{{ session('share') }}');this.textContent='Copied'">Copy</button></p>@endif
</div>
@endif

<div class="card">
  <h2>Your documents</h2>
  @forelse($docs as $d)
    <div class="docgrid" style="margin-bottom:12px"><div class="doccard" data-doc="{{ $d['doc_id'] }}">
      <h3>{{ $d['title'] }}</h3>
      @if(($d['status'] ?? 'ready') === 'ready')
        <span class="meta">{{ $d['pages'] }} pages · {{ $d['chunks'] }} chunks</span>
        <span class="badge">ready</span>
      @elseif(($d['status'] ?? '') === 'failed')
        <span class="status" style="color:var(--danger)">Failed: {{ $d['error'] ?? 'indexing error' }}</span>
      @else
        <span class="status"><span class="spinner"></span> {{ ucfirst($d['status'] ?? 'indexing') }}…</span>
        <div class="progress"><div></div></div>
      @endif
      <div class="actions">
        @if(($d['status'] ?? 'ready') === 'ready' && in_array('docs.share', $user['permissions'] ?? []))
          <form method="POST" action="/share/{{ $d['doc_id'] }}">@csrf<button class="ghost" type="submit">Share link</button></form>
        @endif
        @if(in_array('docs.delete_own', $user['permissions'] ?? []) || in_array('docs.delete_any', $user['permissions'] ?? []))
          <form method="POST" action="/docs/{{ $d['doc_id'] }}/delete"
                onsubmit="return confirm('Delete “{{ $d['title'] }}”? Its chunks, share links and signals go too.')">
            @csrf<button class="danger" type="submit">Delete</button></form>
        @endif
      </div>
      @if(!empty($signals[$d['doc_id']]))
        <table><tr><th>Viewer</th><th>Views</th><th>Seconds</th><th>Forwards</th><th>Intent</th></tr>
        @foreach($signals[$d['doc_id']] as $s)
          <tr><td>{{ $s['viewer'] }}</td><td>{{ $s['views'] }}</td><td>{{ $s['seconds'] }}</td><td>{{ $s['forwards'] }}</td><td>{{ $s['intent_score'] }}</td></tr>
        @endforeach</table>
      @endif
    </div></div>
  @empty
    <p class="meta">No documents yet — upload your first deck above.</p>
  @endforelse
</div>

@if(in_array('docs.ask', $user['permissions'] ?? []))
<div class="card">
  <h2>Ask your documents</h2>
  <form method="POST" action="/ask">
    @csrf
    <select name="doc_id"><option value="">All my documents</option>
      @foreach($docs as $d)@if(($d['status'] ?? 'ready') === 'ready')<option value="{{ $d['doc_id'] }}">{{ $d['title'] }}</option>@endif@endforeach
    </select>
    <input type="text" name="question" placeholder="How much are we raising, and what is revenue?" required>
    <button type="submit">Ask</button>
  </form>
  @if($answer)
    @if($answer['abstained'] ?? false)
      <p class="abstain">The documents do not support an answer to that — abstaining instead of guessing.</p>
    @else
      <p class="answer">{{ $answer['answer'] ?? '' }}</p>
      <div>@foreach($answer['citations'] ?? [] as $c)<span class="badge">{{ $c['title'] }} · p.{{ $c['page'] }}@if($c['section']) · {{ $c['section'] }}@endif</span>@endforeach</div>
    @endif
  @endif
</div>
@else
<div class="card"><p class="meta">Your viewer role can read and ask via share links sent to you.</p></div>
@endif
@endsection
@section('scripts')
<script>
const form=document.getElementById('uploadForm');
if(form){form.addEventListener('submit',()=>{document.getElementById('uploadBtn').disabled=true;
document.getElementById('uploadBtn').textContent='Uploading…';
document.getElementById('uploadProgress').hidden=false;
document.getElementById('uploadHint').hidden=false;});}
// Poll while any document is indexing; reload once all settle.
if(document.querySelector('.spinner')){
  const poll=setInterval(async()=>{
    try{const r=await fetch('/app/docs.json');const docs=await r.json();
      if(!docs.some(d=>['uploading','indexing'].includes(d.status))){
        clearInterval(poll);location.reload();}
    }catch(e){}
  },2000);
}
</script>
@endsection
