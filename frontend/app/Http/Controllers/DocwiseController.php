<?php
namespace App\Http\Controllers;

use Illuminate\Http\Request;
use Illuminate\Support\Facades\Http;

class DocwiseController extends Controller
{
    private string $api;
    public function __construct() { $this->api = env('DOCWISE_API', 'http://api:8000'); }

    private function token(Request $r): ?string { return $r->session()->get('token'); }
    private function user(Request $r): ?array { return $r->session()->get('user'); }
    private function can(Request $r, string $perm): bool
    {
        return in_array($perm, $this->user($r)['permissions'] ?? []);
    }
    private function http(Request $r)
    {
        return Http::timeout(30)->withToken($this->token($r) ?? '');
    }
    private function guard(Request $r)
    {
        return $this->token($r) ? null : redirect('/login');
    }

    public function landing(Request $r)
    {
        return view('landing', ['user' => $this->user($r)]);
    }

    public function loginForm(Request $r)
    {
        if ($this->token($r)) return redirect('/app');
        return view('login');
    }

    public function login(Request $r)
    {
        $r->validate(['email' => 'required|email', 'password' => 'required']);
        try {
            $res = Http::timeout(15)->post($this->api.'/api/auth/login',
                ['email' => $r->input('email'), 'password' => $r->input('password')]);
        } catch (\Throwable $e) {
            return back()->with('error', 'Could not reach the Docwise API. Try again.')->withInput();
        }
        if ($res->failed()) {
            return back()->with('error', $res->json('detail') ?? 'Invalid email or password.')->withInput();
        }
        $r->session()->put('token', $res->json('token'));
        $r->session()->put('user', $res->json('user'));
        return redirect('/app');
    }

    public function logout(Request $r)
    {
        try { $this->http($r)->post($this->api.'/api/auth/logout'); } catch (\Throwable) {}
        $r->session()->forget(['token', 'user']);
        return redirect('/');
    }

    public function home(Request $r)
    {
        if ($g = $this->guard($r)) return $g;
        $docs = []; $error = null;
        try {
            $res = $this->http($r)->get($this->api.'/api/docs');
            if ($res->status() === 401) { $r->session()->forget(['token','user']); return redirect('/login'); }
            if ($res->failed()) $error = $res->json('detail') ?? 'Could not load documents.';
            else $docs = $res->json() ?? [];
        } catch (\Throwable) { $error = 'Could not reach the Docwise API.'; }
        $signals = [];
        if ($this->can($r, 'docs.share')) {
            foreach ($docs as $d) {
                if (($d['status'] ?? 'ready') !== 'ready') continue;
                try {
                    $signals[$d['doc_id']] = $this->http($r)
                        ->get($this->api.'/api/docs/'.$d['doc_id'].'/signals')->json() ?? [];
                } catch (\Throwable) { $signals[$d['doc_id']] = []; }
            }
        }
        return view('home', ['docs' => $docs, 'signals' => $signals, 'error' => $error,
            'user' => $this->user($r), 'answer' => session('answer'),
            'share' => session('share')]);
    }

    public function docsJson(Request $r)
    {
        if (!$this->token($r)) return response()->json([], 401);
        try {
            $res = $this->http($r)->get($this->api.'/api/docs');
            return response()->json($res->json() ?? [], $res->status());
        } catch (\Throwable) {
            return response()->json(['detail' => 'API unreachable'], 502);
        }
    }

    public function upload(Request $r)
    {
        if ($g = $this->guard($r)) return $g;
        if (!$this->can($r, 'docs.upload')) return redirect('/app')->with('error', 'Your role cannot upload documents.');
        $r->validate(['file' => 'required|file|max:20480']);
        $f = $r->file('file');
        $ext = strtolower($f->getClientOriginalExtension());
        if (!in_array($ext, ['pdf', 'txt', 'md'])) {
            return redirect('/app')->with('error', 'Only PDF, TXT or MD files are supported.');
        }
        try {
            $res = Http::timeout(120)->withToken($this->token($r))
                ->attach('file', file_get_contents($f->getRealPath()), $f->getClientOriginalName())
                ->post($this->api.'/api/docs/upload');
        } catch (\Throwable $e) {
            return redirect('/app')->with('error', 'Upload failed: could not reach the Docwise API. The document was not indexed.');
        }
        if ($res->failed()) {
            return redirect('/app')->with('error', 'Upload failed: '.($res->json('detail') ?? ('API returned '.$res->status())));
        }
        return redirect('/app')->with('success', '“'.$f->getClientOriginalName().'” uploaded — indexing now.');
    }

    public function ask(Request $r)
    {
        if ($g = $this->guard($r)) return $g;
        try {
            $res = $this->http($r)->post($this->api.'/api/ask',
                ['question' => $r->input('question'),
                 'doc_id' => $r->input('doc_id') ?: null]);
            if ($res->failed()) {
                return redirect('/app')->with('error', $res->json('detail') ?? 'Ask failed.');
            }
            return redirect('/app')->with('answer', $res->json());
        } catch (\Throwable) {
            return redirect('/app')->with('error', 'Could not reach the Docwise API.');
        }
    }

    public function share(Request $r, string $doc)
    {
        if ($g = $this->guard($r)) return $g;
        $res = $this->http($r)->post($this->api.'/api/docs/'.$doc.'/share');
        if ($res->failed()) return redirect('/app')->with('error', $res->json('detail') ?? 'Share failed.');
        return redirect('/app')->with('share', url('/s/'.$res->json('token')));
    }

    public function deleteDoc(Request $r, string $doc)
    {
        if ($g = $this->guard($r)) return $g;
        $res = $this->http($r)->delete($this->api.'/api/docs/'.$doc);
        if ($res->failed()) return redirect('/app')->with('error', $res->json('detail') ?? 'Delete failed.');
        return redirect('/app')->with('success', 'Document deleted, with its chunks, share links and signals.');
    }

    public function users(Request $r)
    {
        if ($g = $this->guard($r)) return $g;
        if (!$this->can($r, 'users.manage')) return redirect('/app')->with('error', 'Admins only.');
        $users = [];
        try { $users = $this->http($r)->get($this->api.'/api/users')->json() ?? []; }
        catch (\Throwable) {}
        return view('users', ['users' => $users, 'user' => $this->user($r)]);
    }

    public function createUser(Request $r)
    {
        if ($g = $this->guard($r)) return $g;
        $res = $this->http($r)->post($this->api.'/api/users',
            ['email' => $r->input('email'), 'password' => $r->input('password'),
             'role' => $r->input('role', 'user')]);
        if ($res->failed()) return back()->with('error', $res->json('detail') ?? 'Create failed.');
        return back()->with('success', 'User created.');
    }

    public function setRole(Request $r, string $id)
    {
        if ($g = $this->guard($r)) return $g;
        $res = $this->http($r)->patch($this->api.'/api/users/'.$id.'/role',
            ['role' => $r->input('role')]);
        if ($res->failed()) return back()->with('error', $res->json('detail') ?? 'Role change failed.');
        return back()->with('success', 'Role updated.');
    }

    public function deleteUser(Request $r, string $id)
    {
        if ($g = $this->guard($r)) return $g;
        $res = $this->http($r)->delete($this->api.'/api/users/'.$id);
        if ($res->failed()) return back()->with('error', $res->json('detail') ?? 'Delete failed.');
        return back()->with('success', 'User deleted.');
    }

    public function shared(string $token)
    {
        $doc = Http::timeout(15)->get($this->api.'/api/shared/'.$token);
        abort_if($doc->failed(), 404);
        return view('shared', ['doc' => $doc->json(), 'token' => $token,
                               'answer' => session('answer')]);
    }

    public function askShared(Request $r, string $token)
    {
        $res = Http::timeout(60)->post($this->api.'/api/shared/'.$token.'/ask',
            ['question' => $r->input('question'),
             'viewer' => $r->input('viewer', 'viewer')]);
        if ($res->failed()) return back()->with('error', $res->json('detail') ?? 'Ask failed.');
        return redirect('/s/'.$token)->with('answer', $res->json());
    }
}
