@extends('layout')
@section('title','Analytics — Docwise')
@section('content')
<div class="card">
  <h2>Analytics</h2>
  <p class="meta" style="margin-top:0">Who is reading, what they ask, and where intent is warming up.</p>
  @if($error ?? null)
    <p class="meta">Analytics unavailable: {{ $error }}</p>
  @elseif(empty($sections))
    <p class="meta">No analytics yet — share a document and engagement will show up here.</p>
  @else
    @if(!empty($stats))
      <div class="stats">
        @foreach($stats as $stat)
          <div><b>{{ is_bool($stat['value']) ? ($stat['value'] ? 'Yes' : 'No') : $stat['value'] }}</b><span class="meta">{{ $stat['label'] }}</span></div>
        @endforeach
      </div>
    @endif
  @endif
</div>
@if(empty($error) && !empty($sections))
  @foreach($sections as $section)
    @if($section['kind'] !== 'scalar')
      <div class="card">
        <h2>{{ $section['title'] }}</h2>
        @include('partials.data_table', ['section' => $section, 'empty' => 'Nothing recorded yet.'])
      </div>
    @endif
  @endforeach
@endif
@endsection
