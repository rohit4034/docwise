@extends('layout')
@section('title','Your documents — Docwise')
@section('content')
@if($error ?? null)<div class="flash error">{{ $error }}</div>@endif
@if($share ?? null)
<div class="card">
  <h2>Share link ready</h2>
  <p style="margin:0"><a href="{{ $share }}">{{ $share }}</a>
    <button class="ghost" type="button" onclick="navigator.clipboard.writeText(@js($share));this.textContent='Copied'">Copy</button></p>
</div>
@endif

<div class="card">
  <h2>Data rooms</h2>
  @if(!empty($rooms))
    <div>
      @foreach($rooms as $room)
        <span class="badge">{{ $room['name'] ?? 'Untitled room' }}@php
          $count = $room['docs_count'] ?? $room['document_count'] ?? $room['count'] ?? (isset($room['docs']) && is_array($room['docs']) ? count($room['docs']) : null);
        @endphp@if($count !== null) · {{ $count }} {{ $count == 1 ? 'doc' : 'docs' }}@endif</span>
      @endforeach
    </div>
  @else
    <p class="meta">No rooms yet. Group related documents — a fundraise, a deal, a client — into a room.</p>
  @endif
  <form class="inline-form" method="POST" action="/rooms" style="margin-top:12px">
    @csrf
    <input type="text" name="name" placeholder="New room name, e.g. Series A" maxlength="120" required>
    <button class="ghost" type="submit">Create room</button>
  </form>
</div>

@if(in_array('docs.upload', $user['permissions'] ?? []))
<div class="card">
  <h2>Upload a document</h2>
  <form id="uploadForm" method="POST" action="/upload" enctype="multipart/form-data">
    @csrf
    <input type="file" name="file" accept=".pdf,.txt,.md,.csv,.xlsx,.pptx,.docx" required>
    <p class="meta" style="margin-top:0">PDF, TXT, MD, CSV, XLSX, PPTX or DOCX.</p>
    @if(!empty($rooms))
      <label class="field" for="uploadRoom">Room (optional)</label>
      <select id="uploadRoom" name="room_id">
        <option value="">No room</option>
        @foreach($rooms as $room)
          <option value="{{ $room['id'] ?? $room['room_id'] ?? '' }}">{{ $room['name'] ?? 'Untitled room' }}</option>
        @endforeach
      </select>
    @endif
    <button id="uploadBtn" type="submit">Upload &amp; index</button>
    <div id="uploadProgress" class="progress" hidden><div></div></div>
    <p id="uploadHint" class="meta" hidden>Uploading… indexing runs in the background; status updates below.</p>
  </form>
</div>
@endif

<div class="card">
  <h2>Your documents</h2>
  @forelse($docs as $d)
    @php
      $docRoomId = $d['room_id'] ?? ($d['room']['id'] ?? $d['room']['room_id'] ?? null);
      $docRoomName = $d['room_name'] ?? ($d['room']['name'] ?? null);
      if ($docRoomName === null && $docRoomId !== null) {
          foreach ($rooms as $room) {
              if ((string) ($room['id'] ?? $room['room_id'] ?? '') === (string) $docRoomId) { $docRoomName = $room['name'] ?? null; break; }
          }
      }
      $docSummary = $d['summary'] ?? null;
      $docQuestions = $d['suggested_questions'] ?? [];
      if (($summary['doc_id'] ?? null) === ($d['doc_id'] ?? null)) {
          $docSummary = $summary['summary'] ?? $docSummary;
          if (!empty($summary['suggested_questions'])) $docQuestions = $summary['suggested_questions'];
      }
    @endphp
    <div class="docgrid" style="margin-bottom:12px"><div class="doccard" data-doc="{{ $d['doc_id'] }}">
      <h3>{{ $d['title'] }}</h3>
      @if(($d['status'] ?? 'ready') === 'ready')
        <span class="meta">{{ $d['pages'] ?? '—' }} pages · {{ $d['chunks'] ?? '—' }} chunks</span>
        <span class="badge">ready</span>
      @elseif(($d['status'] ?? '') === 'failed')
        <span class="status" style="color:var(--danger)">Failed: {{ $d['error'] ?? 'indexing error' }}</span>
      @else
        <span class="status"><span class="spinner"></span> {{ ucfirst($d['status'] ?? 'indexing') }}…</span>
        <div class="progress"><div></div></div>
      @endif
      @if($docRoomName)<span class="badge">{{ $docRoomName }}</span>@endif

      @if($docSummary)
        <p class="summary">{{ $docSummary }}</p>
      @endif
      @if(!empty($docQuestions))
        <div class="suggested">
          @foreach($docQuestions as $q)
            <button class="ghost suggested-q" type="button" data-doc="{{ $d['doc_id'] }}" data-q="{{ $q }}">{{ $q }}</button>
          @endforeach
        </div>
      @endif

      <div class="actions">
        @if(($d['status'] ?? 'ready') === 'ready' && !$docSummary)
          <a class="btn ghost" href="/docs/{{ $d['doc_id'] }}/summary">Summary</a>
        @endif
        @if(in_array('docs.delete_own', $user['permissions'] ?? []) || in_array('docs.delete_any', $user['permissions'] ?? []))
          <form method="POST" action="/docs/{{ $d['doc_id'] }}/delete"
                onsubmit="return confirm('Delete “{{ $d['title'] }}”? Its chunks, share links and signals go too.')">
            @csrf<button class="danger" type="submit">Delete</button></form>
        @endif
      </div>

      @if(!empty($rooms))
        <details>
          <summary>Move to room</summary>
          <div class="panel">
            <form class="inline-form" method="POST" action="/docs/{{ $d['doc_id'] }}/room">
              @csrf
              <select name="room_id" aria-label="Room">
                <option value="" @selected($docRoomId === null)>No room</option>
                @foreach($rooms as $room)
                  @php $rid = $room['id'] ?? $room['room_id'] ?? ''; @endphp
                  <option value="{{ $rid }}" @selected((string) $rid === (string) $docRoomId)>{{ $room['name'] ?? 'Untitled room' }}</option>
                @endforeach
              </select>
              <button class="ghost" type="submit">Move</button>
            </form>
          </div>
        </details>
      @endif

      @if(($d['status'] ?? 'ready') === 'ready' && in_array('docs.share', $user['permissions'] ?? []))
        <details>
          <summary>Share link</summary>
          <div class="panel">
            <form method="POST" action="/share/{{ $d['doc_id'] }}">
              @csrf
              <label class="field" for="viewer-{{ $d['doc_id'] }}">Viewer email (optional — restricts the link to them)</label>
              <input id="viewer-{{ $d['doc_id'] }}" type="email" name="viewer_email" placeholder="investor@example.com">
              <label class="field" for="expires-{{ $d['doc_id'] }}">Expires in days (optional)</label>
              <input id="expires-{{ $d['doc_id'] }}" type="number" name="expires_in_days" min="1" max="365" placeholder="Never">
              <label class="check"><input type="checkbox" name="allow_ask" value="1" checked> Allow questions</label>
              <label class="check"><input type="checkbox" name="allow_download" value="1"> Allow download</label>
              <button class="ghost" type="submit">Create share link</button>
            </form>
          </div>
        </details>
      @endif

      @if(!empty($signals[$d['doc_id']]))
        <div class="tablewrap"><table><tr><th>Viewer</th><th>Views</th><th>Seconds</th><th>Forwards</th><th>Intent</th><th>Decision P(high intent)</th></tr>
        @foreach($signals[$d['doc_id']] as $s)
          <tr><td>{{ $s['viewer'] }}</td><td>{{ $s['views'] }}</td><td>{{ $s['seconds'] }}</td><td>{{ $s['forwards'] }}</td><td>{{ $s['intent_score'] }}</td><td>{{ isset($s['decision']['prob']) ? round($s['decision']['prob'] * 100) . '%' : '—' }}</td></tr>
        @endforeach</table></div>
      @endif
    </div></div>
  @empty
    <p class="meta">No documents yet — upload your first deck above.</p>
  @endforelse
</div>

@if(in_array('docs.ask', $user['permissions'] ?? []))
<div class="card" id="askCard">
  <h2>Ask your documents</h2>
  <form method="POST" action="/ask">
    @csrf
    <select name="doc_id" id="askDoc"><option value="">All my documents</option>
      @foreach($docs as $d)
        @if(($d['status'] ?? 'ready') === 'ready')<option value="{{ $d['doc_id'] }}">{{ $d['title'] }}</option>@endif
      @endforeach
    </select>
    <input type="text" name="question" id="askQuestion" placeholder="How much are we raising, and what is revenue?" required>
    <button type="submit">Ask</button>
  </form>
  @if($answer)
    @if($answer['abstained'] ?? false)
      <p class="abstain">The documents do not support an answer to that — abstaining instead of guessing.</p>
    @else
      <p class="answer">{{ $answer['answer'] ?? '' }}</p>
      <div>@foreach($answer['citations'] ?? [] as $c)<span class="badge">{{ $c['title'] }} · p.{{ $c['page'] }}@if($c['section']) · {{ $c['section'] }}@endif</span>@endforeach</div>
      @if(isset($answer['decision']['citations'][0]['prob']))<p class="meta">Decision judge (advisory): citation support {{ round($answer['decision']['citations'][0]['prob'] * 100) }}% · deterministic verification remains authoritative.</p>@endif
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
// Suggested questions fill the ask box, scoped to their document.
document.querySelectorAll('.suggested-q').forEach(btn=>{
  btn.addEventListener('click',()=>{
    const q=document.getElementById('askQuestion'),sel=document.getElementById('askDoc');
    if(!q)return;
    if(sel)sel.value=btn.dataset.doc||'';
    q.value=btn.dataset.q||'';
    document.getElementById('askCard').scrollIntoView({behavior:'smooth',block:'center'});
    q.focus();
  });
});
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
