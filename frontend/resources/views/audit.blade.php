@extends('layout')
@section('title','Audit log — Docwise')
@section('content')
<div class="card">
  <h2>Audit log</h2>
  <p class="meta" style="margin-top:0">Who did what, and when — uploads, shares, role changes and deletions.</p>
  @if($error ?? null)<p class="meta">Audit log unavailable: {{ $error }}</p>@endif
</div>
@if(empty($error))
  @forelse($sections as $section)
    <div class="card">
      <h2>{{ $section['title'] }}</h2>
      @include('partials.data_table', ['section' => $section, 'empty' => 'No audit events yet.'])
    </div>
  @empty
    <div class="card"><p class="meta">No audit events yet.</p></div>
  @endforelse
@endif
@endsection
