@extends('layout')
@section('title','Log in — Docwise')
@section('content')
<div class="card" style="max-width:420px;margin:40px auto">
  <h2>Log in</h2>
  <form method="POST" action="/login">
    @csrf
    <input type="email" name="email" placeholder="Email" required value="{{ old('email') }}" autocomplete="email">
    <input type="password" name="password" placeholder="Password" required autocomplete="current-password">
    <button type="submit" style="width:100%">Log in</button>
  </form>
  <p class="meta">New to Docwise? <a href="/signup">Create an account</a> · <a href="/forgot-password">Forgot your password?</a></p>
  <details>
    <summary>Resend verification email</summary>
    <div class="panel">
      <form method="POST" action="/resend-verification">
        @csrf
        <input type="email" name="email" placeholder="Account email" required value="{{ old('email') }}" autocomplete="email">
        <button class="ghost" type="submit" style="width:100%">Resend verification link</button>
      </form>
    </div>
  </details>
  <p class="meta">Viewers with a share link do not need an account.</p>
</div>
@endsection
