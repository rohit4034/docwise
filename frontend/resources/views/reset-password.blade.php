@extends('layout')
@section('title','Reset your password — Docwise')
@section('content')
<div class="card" style="max-width:420px;margin:40px auto">
  <h2>Set a new password</h2>
  <form method="POST" action="/reset-password">
    @csrf
    <input type="hidden" name="token" value="{{ $token }}">
    <label class="field" for="password">New password</label>
    <input id="password" type="password" name="password" placeholder="At least 8 characters" required minlength="8" autocomplete="new-password">
    <label class="field" for="password_confirmation">Confirm new password</label>
    <input id="password_confirmation" type="password" name="password_confirmation" placeholder="Repeat your new password" required minlength="8" autocomplete="new-password">
    <button type="submit" style="width:100%">Update password</button>
  </form>
  <p class="meta">Link expired? <a href="/forgot-password">Request a new one</a>.</p>
</div>
@endsection
