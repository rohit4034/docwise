@extends('layout')
@section('title','Create your account — Docwise')
@section('content')
<div class="card" style="max-width:420px;margin:40px auto">
  <h2>Create your account</h2>
  <p class="meta">Upload a document, share it, and let viewers ask questions answered with verified page citations.</p>
  <form method="POST" action="/signup">
    @csrf
    <label class="field" for="name">Name</label>
    <input id="name" type="text" name="name" placeholder="Your name" required maxlength="120" value="{{ old('name') }}" autocomplete="name">
    <label class="field" for="email">Email</label>
    <input id="email" type="email" name="email" placeholder="you@company.com" required value="{{ old('email') }}" autocomplete="email">
    <label class="field" for="password">Password</label>
    <input id="password" type="password" name="password" placeholder="At least 8 characters" required minlength="8" autocomplete="new-password">
    <label class="field" for="password_confirmation">Confirm password</label>
    <input id="password_confirmation" type="password" name="password_confirmation" placeholder="Repeat your password" required minlength="8" autocomplete="new-password">
    <button type="submit" style="width:100%">Create account</button>
  </form>
  <p class="meta">We'll email you a verification link — your account activates once you click it. Already have an account? <a href="/login">Log in</a>.</p>
</div>
@endsection
