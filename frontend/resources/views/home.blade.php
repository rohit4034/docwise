@extends('layout')
@section('content')
<div class="card">
  <h2>Upload a document</h2>
  <form method="POST" action="/upload" enctype="multipart/form-data">
    @csrf
    <input type="file" name="file" accept=".pdf,.txt,.md" required>
    <button type="submit">Upload &amp; index</button>
  </form>
  @if(session('share'))<p>Share link: <a href="{{ session('share') }}">{{ session('share') }}</a></p>@endif
</div>

<div class="card">
  <h2>Your documents</h2>
  @forelse($docs as $d)
    <div class="doc">
      <div>{{ $d['title'] }} <span class="meta">· {{ $d['pages'] }} pages · {{ $d['chunks'] }} chunks</span></div>
      <form method="POST" action="/share/{{ $d['doc_id'] }}">@csrf<button type="submit">Share link</button></form>
    </div>
    @if(!empty($signals[$d['doc_id']]))
      <table><tr><th>Viewer</th><th>Views</th><th>Seconds</th><th>Forwards</th><th>Intent</th></tr>
      @foreach($signals[$d['doc_id']] as $s)
        <tr><td>{{ $s['viewer'] }}</td><td>{{ $s['views'] }}</td><td>{{ $s['seconds'] }}</td><td>{{ $s['forwards'] }}</td><td>{{ $s['intent_score'] }}</td></tr>
      @endforeach</table>
    @endif
  @empty
    <p class="meta">No documents yet — upload your first deck above.</p>
  @endforelse
</div>

<div class="card">
  <h2>Ask your documents</h2>
  <form method="POST" action="/ask">
    @csrf
    <select name="doc_id"><option value="">All documents</option>
      @foreach($docs as $d)<option value="{{ $d['doc_id'] }}">{{ $d['title'] }}</option>@endforeach
    </select>
    <input type="text" name="question" placeholder="How much are we raising, and what is revenue?" required>
    <button type="submit">Ask</button>
  </form>
  @if($answer)
    @if($answer['abstained'] ?? false)
      <p class="abstain">The documents do not support an answer to that — abstaining instead of guessing.</p>
    @else
      <p class="answer">{{ $answer['answer'] ?? '' }}</p>
      @foreach($answer['citations'] ?? [] as $c)
        <div class="cite">↳ {{ $c['title'] }}, page {{ $c['page'] }}@if($c['section']) · {{ $c['section'] }}@endif</div>
      @endforeach
    @endif
  @endif
</div>
@endsection
