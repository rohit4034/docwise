@extends('layout')
@section('title','Users — Docwise')
@section('content')
<div class="card">
  <h2>Users</h2>
  <table><tr><th>Email</th><th>Role</th><th></th><th></th></tr>
  @foreach($users as $u)
    <tr><td>{{ $u['email'] }}</td><td><span class="badge role">{{ str_replace('_',' ',$u['role']) }}</span></td>
    <td>@if(in_array('users.assign_role', $user['permissions'] ?? []) && $u['id'] !== $user['id'])
      <form method="POST" action="/admin/users/{{ $u['id'] }}/role" style="display:flex;gap:6px">@csrf
        <select name="role" style="margin:0;width:auto">
          @foreach(['viewer','user','admin','super_admin'] as $role)
            <option value="{{ $role }}" @selected($u['role']===$role)>{{ str_replace('_',' ',$role) }}</option>
          @endforeach
        </select><button class="ghost" type="submit">Set</button></form>@endif</td>
    <td>@if(in_array('users.delete', $user['permissions'] ?? []) && $u['id'] !== $user['id'])
      <form method="POST" action="/admin/users/{{ $u['id'] }}/delete"
            onsubmit="return confirm('Delete user {{ $u['email'] }}?')">@csrf
        <button class="danger" type="submit">Delete</button></form>@endif</td></tr>
  @endforeach</table>
</div>
<div class="card">
  <h2>Create user</h2>
  <form method="POST" action="/admin/users">@csrf
    <input type="email" name="email" placeholder="Email" required>
    <input type="password" name="password" placeholder="Password (8+ chars)" required>
    <select name="role">
      <option value="viewer">Viewer — read/ask shared</option>
      <option value="user" selected>User — upload/ask/delete own</option>
      @if(in_array('users.assign_role', $user['permissions'] ?? []))
      <option value="admin">Admin — manage users/docs</option>
      <option value="super_admin">Super admin — everything</option>@endif
    </select>
    <button type="submit">Create</button>
  </form>
</div>
@endsection
