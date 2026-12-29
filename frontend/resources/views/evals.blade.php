@extends('layout')
@section('title','Evals — Docwise')
@section('content')
<div class="card">
  <h2>Evals</h2>
  <p class="meta" style="margin-top:0">Answer quality, measured — retrieval, citations and abstention, run against known questions.</p>
  @if($error ?? null)<p class="meta">Evals unavailable: {{ $error }}</p>@endif
</div>
@if(empty($error))
  @forelse($sections as $section)
    <div class="card">
      <h2>{{ $section['title'] }}</h2>
      @include('partials.data_table', ['section' => $section, 'empty' => 'No eval runs yet.'])
    </div>
  @empty
    <div class="card"><p class="meta">No eval runs yet.</p></div>
  @endforelse
@endif
@endsection
