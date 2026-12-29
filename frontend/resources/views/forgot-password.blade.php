@extends('layout')
@section('title','Forgot your password — Docwise')
@section('content')
<div class="card" style="max-width:420px;margin:40px auto">
  <h2>Forgot your password?</h2>
  <p class="meta">Enter your account email and we'll send you a reset link.</p>
  <form method="POST" action="/forgot-password">
    @csrf
    <input type="email" name="email" placeholder="Email" required value="{{ old('email') }}" autocomplete="email">
    <button type="submit" style="width:100%">Send reset link</button>
  </form>
  <p class="meta">Remembered it? <a href="/login">Log in</a>. New to Docwise? <a href="/signup">Create an account</a>.</p>
</div>
@endsection
