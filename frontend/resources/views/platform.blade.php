@extends('layout')
@section('title','Platform — Docwise')
@section('content')
@if($newKey ?? null)
<div class="card">
  <h2>Your new API key</h2>
  <p style="margin:0"><code>{{ $newKey }}</code>
    <button class="ghost" type="button" onclick="navigator.clipboard.writeText(@js($newKey));this.textContent='Copied'">Copy</button></p>
  <p class="meta">Shown only once — store it somewhere safe. Anyone with this key can act as you via the API.</p>
</div>
@endif

<div class="card">
  <h2>API keys</h2>
  @if($keysError ?? null)
    <p class="meta">API keys unavailable: {{ $keysError }}</p>
  @else
    @include('partials.data_table', [
      'section' => ['kind' => 'table', 'rows' => $apiKeys, 'value' => null],
      'deleteBase' => '/platform/api-keys',
      'empty' => 'No API keys yet.',
    ])
  @endif
  <form class="inline-form" method="POST" action="/platform/api-keys" style="margin-top:14px">
    @csrf
    <input type="text" name="name" placeholder="Key name, e.g. Zapier" maxlength="120" required>
    <button type="submit">Create key</button>
  </form>
</div>

<div class="card">
  <h2>Webhooks</h2>
  <p class="meta" style="margin-top:0">Docwise POSTs events to your URL as documents are indexed, shared and viewed.</p>
  @if($hooksError ?? null)
    <p class="meta">Webhooks unavailable: {{ $hooksError }}</p>
  @else
    @include('partials.data_table', [
      'section' => ['kind' => 'table', 'rows' => $webhooks, 'value' => null],
      'deleteBase' => '/platform/webhooks',
      'empty' => 'No webhooks yet.',
    ])
  @endif
  <form method="POST" action="/platform/webhooks" style="margin-top:14px">
    @csrf
    <label class="field" for="hookUrl">Endpoint URL</label>
    <input id="hookUrl" type="url" name="url" placeholder="https://example.com/hooks/docwise" required>
    <label class="field" for="hookEvents">Events (optional, comma-separated — blank means all)</label>
    <input id="hookEvents" type="text" name="events" placeholder="document.ready, share.viewed">
    <button type="submit">Add webhook</button>
  </form>
</div>
@endsection
