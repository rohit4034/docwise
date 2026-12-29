@extends('layout')
@section('title','Log in — Docwise')
@section('content')
<div class="card" style="max-width:420px;margin:40px auto">
  <h2>Log in</h2>
  <form method="POST" action="/login">
    @csrf
    <input type="email" name="email" placeholder="Email" required value="{{ old('email') }}">
    <input type="password" name="password" placeholder="Password" required>
    <button type="submit" style="width:100%">Log in</button>
  </form>
  <p class="meta">Accounts are created by an admin. Viewers with a share link do not need an account.</p>
</div>
@endsection
