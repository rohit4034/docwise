@extends('layout')
@section('content')
<div class="card">
  <h2>{{ $doc['title'] }}</h2>
  <p class="meta">{{ $doc['pages'] }} pages · shared with you via Docwise</p>
  <form method="POST" action="/s/{{ $token }}/ask">
    @csrf
    <input type="text" name="viewer" placeholder="Your name or email (so the sender knows you engaged)">
    <input type="text" name="question" placeholder="Ask anything about this document…" required>
    <button type="submit">Ask</button>
  </form>
  @if($answer)
    @if($answer['abstained'] ?? false)
      <p class="abstain">This document does not answer that question.</p>
    @else
      <p class="answer">{{ $answer['answer'] ?? '' }}</p>
      @foreach($answer['citations'] ?? [] as $c)
        <div class="cite">↳ page {{ $c['page'] }}@if($c['section']) · {{ $c['section'] }}@endif</div>
      @endforeach
    @endif
  @endif
</div>
@endsection
