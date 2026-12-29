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

    /** GET an API path; returns ['status'=>int,'data'=>mixed,'error'=>?string]. */
    private function apiGet(Request $r, string $path): array
    {
        try {
            $res = $this->http($r)->get($this->api.$path);
        } catch (\Throwable) {
            return ['status' => 0, 'data' => null, 'error' => 'Could not reach the Docwise API.'];
        }
        if ($res->failed()) {
            return ['status' => $res->status(), 'data' => null,
                    'error' => $res->json('detail') ?? ('API returned '.$res->status())];
        }
        return ['status' => $res->status(), 'data' => $res->json(), 'error' => null];
    }

    /** Unwrap a list payload that may be bare or nested under a wrapper key. */
    private function asList(mixed $data, array $keys = []): array
    {
        if (!is_array($data)) return [];
        if (array_is_list($data)) return $data;
        foreach (array_merge($keys, ['data', 'items', 'results']) as $k) {
            if (isset($data[$k]) && is_array($data[$k])) return array_values($data[$k]);
        }
        return [];
    }

    private function sessionExpired(Request $r, array $res): bool
    {
        if (($res['status'] ?? 0) !== 401) return false;
        $r->session()->forget(['token', 'user']);
        return true;
    }

    /**
     * Normalise an arbitrary API payload into renderable sections:
     * each ['title'=>string,'kind'=>'scalar|kv|table|list','value'=>mixed,'rows'=>array].
     * $order lists preferred keys first; any extra keys follow.
     */
    private function sections(mixed $data, array $order = [], string $fallbackTitle = 'Results'): array
    {
        if (is_array($data) && array_is_list($data)) {
            return [['title' => $fallbackTitle, 'kind' => $this->rowsKind($data),
                     'value' => null, 'rows' => $data]];
        }
        if (!is_array($data)) {
            return $data === null ? [] : [['title' => $fallbackTitle, 'kind' => 'scalar',
                                           'value' => $data, 'rows' => []]];
        }
        $keys = array_merge(array_intersect($order, array_keys($data)),
                            array_diff(array_keys($data), $order));
        $out = [];
        foreach ($keys as $k) {
            $v = $data[$k];
            $title = ucwords(str_replace(['_', '-'], ' ', (string) $k));
            if (is_array($v) && array_is_list($v)) {
                $out[] = ['title' => $title, 'kind' => $this->rowsKind($v), 'value' => null, 'rows' => $v];
            } elseif (is_array($v)) {
                $out[] = ['title' => $title, 'kind' => 'kv', 'value' => $v, 'rows' => []];
            } else {
                $out[] = ['title' => $title, 'kind' => 'scalar', 'value' => $v, 'rows' => []];
            }
        }
        return $out;
    }

    private function rowsKind(array $rows): string
    {
        foreach ($rows as $row) {
            if (is_array($row)) return 'table';
        }
        return 'list';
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
            $detail = $res->json('detail') ?? 'Invalid email or password.';
            if (str_starts_with($detail, 'email_not_verified:')) {
                $detail = 'Please verify your email first — use the link we sent, or resend it below.';
            }
            return back()->with('error', $detail)->withInput($r->only('email'));
        }
        $r->session()->put('token', $res->json('token'));
        $r->session()->put('user', $res->json('user'));
        return redirect('/app');
    }

    /** POST to a public auth endpoint, forwarding the visitor IP so the
     *  API can rate-limit per visitor, not per web container. */
    private function authPost(Request $r, string $path, array $payload)
    {
        return Http::timeout(15)
            ->withHeaders(['X-Forwarded-For' => $r->ip() ?? ''])
            ->post($this->api.$path, $payload);
    }

    public function signupForm(Request $r)
    {
        if ($this->token($r)) return redirect('/app');
        return view('signup');
    }

    public function signup(Request $r)
    {
        $r->validate([
            'name' => 'required|string|max:120',
            'email' => 'required|email|max:254',
            'password' => 'required|string|min:8|max:256|confirmed',
        ]);
        try {
            $res = $this->authPost($r, '/api/auth/register', [
                'name' => trim($r->input('name')),
                'email' => trim($r->input('email')),
                'password' => $r->input('password'),
            ]);
        } catch (\Throwable) {
            return back()->with('error', 'Could not reach the Docwise API. Try again.')
                ->withInput($r->only(['name', 'email']));
        }
        if ($res->failed()) {
            return back()->with('error', $res->json('detail') ?? 'Sign up failed. Try again.')
                ->withInput($r->only(['name', 'email']));
        }
        // Identical message whether the email is new or already
        // registered — the API deliberately does not distinguish.
        return redirect('/login')->with('success',
            $res->json('message') ?? 'Check your email to verify your account.');
    }

    public function verifyEmail(Request $r)
    {
        $token = (string) $r->query('token', '');
        if ($token === '') return redirect('/login')->with('error', 'That verification link is invalid or expired.');
        try {
            $res = $this->authPost($r, '/api/auth/verify-email', ['token' => $token]);
        } catch (\Throwable) {
            return redirect('/login')->with('error', 'Could not reach the Docwise API. Try the link again.');
        }
        if ($res->failed()) {
            return redirect('/login')->with('error',
                'That verification link is invalid or expired. Log in to request a new one, or use “Resend verification” below.');
        }
        return redirect('/login')->with('success', 'Email verified — log in to open your documents.');
    }

    public function resendVerification(Request $r)
    {
        $r->validate(['email' => 'required|email|max:254']);
        try {
            $res = $this->authPost($r, '/api/auth/resend-verification',
                ['email' => trim($r->input('email'))]);
        } catch (\Throwable) {
            return back()->with('error', 'Could not reach the Docwise API. Try again.')->withInput();
        }
        if ($res->failed()) {
            return back()->with('error', $res->json('detail') ?? 'Could not resend. Try again.')->withInput();
        }
        return redirect('/login')->with('success',
            $res->json('message') ?? 'If that account still needs verification, a new link is on its way.');
    }

    public function forgotPasswordForm(Request $r)
    {
        if ($this->token($r)) return redirect('/app');
        return view('forgot-password');
    }

    public function forgotPassword(Request $r)
    {
        $r->validate(['email' => 'required|email|max:254']);
        try {
            $res = $this->authPost($r, '/api/auth/forgot-password',
                ['email' => trim($r->input('email'))]);
        } catch (\Throwable) {
            return back()->with('error', 'Could not reach the Docwise API. Try again.')->withInput();
        }
        if ($res->failed()) {
            return back()->with('error', $res->json('detail') ?? 'Could not send the reset link.')->withInput();
        }
        return redirect('/login')->with('success',
            $res->json('message') ?? 'If an account exists for that email, a reset link is on its way.');
    }

    public function resetPasswordForm(Request $r)
    {
        return view('reset-password', ['token' => (string) $r->query('token', '')]);
    }

    public function resetPassword(Request $r)
    {
        $r->validate([
            'token' => 'required|string',
            'password' => 'required|string|min:8|max:256|confirmed',
        ]);
        try {
            $res = $this->authPost($r, '/api/auth/reset-password', [
                'token' => $r->input('token'),
                'password' => $r->input('password'),
            ]);
        } catch (\Throwable) {
            return back()->with('error', 'Could not reach the Docwise API. Try again.');
        }
        if ($res->failed()) {
            return redirect('/forgot-password')->with('error',
                'That reset link is invalid or expired. Request a new one.');
        }
        return redirect('/login')->with('success', 'Password updated — log in with your new password.');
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
            else $docs = $this->asList($res->json(), ['docs', 'documents']);
        } catch (\Throwable) { $error = 'Could not reach the Docwise API.'; }

        $roomsRes = $this->apiGet($r, '/api/rooms');
        if ($this->sessionExpired($r, $roomsRes)) return redirect('/login');
        $rooms = $this->asList($roomsRes['data'], ['rooms']);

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
        return view('home', ['docs' => $docs, 'rooms' => $rooms, 'signals' => $signals,
            'error' => $error, 'user' => $this->user($r), 'answer' => session('answer'),
            'share' => session('share'), 'summary' => session('summary')]);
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

    public function createRoom(Request $r)
    {
        if ($g = $this->guard($r)) return $g;
        $r->validate(['name' => 'required|string|max:120']);
        try {
            $res = $this->http($r)->post($this->api.'/api/rooms',
                ['name' => trim($r->input('name'))]);
        } catch (\Throwable) {
            return redirect('/app')->with('error', 'Could not reach the Docwise API.');
        }
        if ($res->failed()) return redirect('/app')->with('error', $res->json('detail') ?? 'Could not create the room.');
        return redirect('/app')->with('success', 'Room “'.trim($r->input('name')).'” created.');
    }

    public function moveDocToRoom(Request $r, string $doc)
    {
        if ($g = $this->guard($r)) return $g;
        $roomId = $r->input('room_id');
        try {
            $res = $this->http($r)->post($this->api.'/api/docs/'.$doc.'/room',
                ['room_id' => ($roomId === '' || $roomId === null) ? null : $roomId]);
        } catch (\Throwable) {
            return redirect('/app')->with('error', 'Could not reach the Docwise API.');
        }
        if ($res->failed()) return redirect('/app')->with('error', $res->json('detail') ?? 'Could not move the document.');
        return redirect('/app')->with('success', 'Document moved.');
    }

    public function upload(Request $r)
    {
        if ($g = $this->guard($r)) return $g;
        if (!$this->can($r, 'docs.upload')) return redirect('/app')->with('error', 'Your role cannot upload documents.');
        $r->validate(['file' => 'required|file|max:20480']);
        $f = $r->file('file');
        $ext = strtolower($f->getClientOriginalExtension());
        if (!in_array($ext, ['pdf', 'txt', 'md', 'csv', 'xlsx', 'pptx', 'docx'])) {
            return redirect('/app')->with('error', 'Only PDF, TXT, MD, CSV, XLSX, PPTX or DOCX files are supported.');
        }
        $fields = [];
        if ($r->filled('room_id')) $fields['room_id'] = $r->input('room_id');
        try {
            $res = Http::timeout(120)->withToken($this->token($r))
                ->attach('file', file_get_contents($f->getRealPath()), $f->getClientOriginalName())
                ->post($this->api.'/api/docs/upload', $fields);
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

    public function docSummary(Request $r, string $doc)
    {
        if ($g = $this->guard($r)) return $g;
        $res = $this->apiGet($r, '/api/docs/'.$doc.'/summary');
        if ($this->sessionExpired($r, $res)) return redirect('/login');
        if ($res['error']) return redirect('/app')->with('error', $res['error']);
        $data = is_array($res['data']) ? $res['data'] : [];
        return redirect('/app')->with('summary', [
            'doc_id' => $doc,
            'summary' => $data['summary'] ?? null,
            'suggested_questions' => $data['suggested_questions'] ?? [],
        ]);
    }

    public function share(Request $r, string $doc)
    {
        if ($g = $this->guard($r)) return $g;
        $r->validate([
            'viewer_email' => 'nullable|email|max:254',
            'expires_in_days' => 'nullable|integer|min:1|max:365',
        ]);
        $payload = [
            'allow_download' => $r->boolean('allow_download'),
            'allow_ask' => $r->boolean('allow_ask'),
        ];
        if ($r->filled('viewer_email')) $payload['viewer_email'] = trim($r->input('viewer_email'));
        if ($r->filled('expires_in_days')) $payload['expires_in_days'] = (int) $r->input('expires_in_days');
        try {
            $res = $this->http($r)->post($this->api.'/api/docs/'.$doc.'/share', $payload);
        } catch (\Throwable) {
            return redirect('/app')->with('error', 'Could not reach the Docwise API.');
        }
        if ($res->failed()) return redirect('/app')->with('error', $res->json('detail') ?? 'Share failed.');
        return redirect('/app')->with('share', url('/s/'.$res->json('token')));
    }

    public function deleteDoc(Request $r, string $doc)
    {
        if ($g = $this->guard($r)) return $g;
        try {
            $res = $this->http($r)->delete($this->api.'/api/docs/'.$doc);
        } catch (\Throwable) {
            return redirect('/app')->with('error', 'Could not reach the Docwise API.');
        }
        if ($res->failed()) return redirect('/app')->with('error', $res->json('detail') ?? 'Delete failed.');
        return redirect('/app')->with('success', 'Document deleted, with its chunks, share links and signals.');
    }

    public function analytics(Request $r)
    {
        if ($g = $this->guard($r)) return $g;
        $res = $this->apiGet($r, '/api/analytics');
        if ($this->sessionExpired($r, $res)) return redirect('/login');
        $sections = $res['error'] ? [] : $this->sections($res['data'],
            ['docs', 'page_views', 'questions', 'intent', 'alerts'], 'Analytics');
        // Headline numbers: scalar sections, or row counts for list sections.
        $stats = [];
        foreach ($sections as $s) {
            if ($s['kind'] === 'scalar') $stats[] = ['label' => $s['title'], 'value' => $s['value']];
            elseif (in_array($s['kind'], ['table', 'list'])) $stats[] = ['label' => $s['title'], 'value' => count($s['rows'])];
        }
        return view('analytics', ['sections' => $sections, 'stats' => $stats,
            'error' => $res['error'], 'user' => $this->user($r)]);
    }

    public function evals(Request $r)
    {
        if ($g = $this->guard($r)) return $g;
        $res = $this->apiGet($r, '/api/evals');
        if ($this->sessionExpired($r, $res)) return redirect('/login');
        return view('evals', ['sections' => $res['error'] ? [] : $this->sections($res['data'],
            ['summary', 'categories', 'trend', 'gate', 'grader_calibration', 'failures'], 'Eval runs'),
            'error' => $res['error'], 'user' => $this->user($r)]);
    }

    public function audit(Request $r)
    {
        if ($g = $this->guard($r)) return $g;
        $res = $this->apiGet($r, '/api/audit');
        if ($this->sessionExpired($r, $res)) return redirect('/login');
        return view('audit', ['sections' => $res['error'] ? [] : $this->sections($res['data'],
            ['events', 'audit', 'entries', 'logs'], 'Audit events'),
            'error' => $res['error'], 'user' => $this->user($r)]);
    }

    public function platform(Request $r)
    {
        if ($g = $this->guard($r)) return $g;
        $keys = $this->apiGet($r, '/api/api-keys');
        if ($this->sessionExpired($r, $keys)) return redirect('/login');
        $hooks = $this->apiGet($r, '/api/webhooks');
        if ($this->sessionExpired($r, $hooks)) return redirect('/login');
        return view('platform', [
            'apiKeys' => $this->asList($keys['data'], ['api_keys', 'keys']),
            'webhooks' => $this->asList($hooks['data'], ['webhooks']),
            'keysError' => $keys['error'], 'hooksError' => $hooks['error'],
            'newKey' => session('new_api_key'), 'user' => $this->user($r),
        ]);
    }

    public function createApiKey(Request $r)
    {
        if ($g = $this->guard($r)) return $g;
        $r->validate(['name' => 'required|string|max:120']);
        try {
            $res = $this->http($r)->post($this->api.'/api/api-keys',
                ['name' => trim($r->input('name'))]);
        } catch (\Throwable) {
            return redirect('/platform')->with('error', 'Could not reach the Docwise API.');
        }
        if ($res->failed()) return redirect('/platform')->with('error', $res->json('detail') ?? 'Could not create the API key.');
        $secret = $res->json('key') ?? $res->json('api_key') ?? $res->json('token') ?? $res->json('secret');
        return redirect('/platform')
            ->with('success', 'API key created.'.($secret ? ' Copy it now — it is shown only once.' : ''))
            ->with('new_api_key', $secret);
    }

    public function deleteApiKey(Request $r, string $id)
    {
        if ($g = $this->guard($r)) return $g;
        try {
            $res = $this->http($r)->delete($this->api.'/api/api-keys/'.$id);
        } catch (\Throwable) {
            return redirect('/platform')->with('error', 'Could not reach the Docwise API.');
        }
        if ($res->failed()) return redirect('/platform')->with('error', $res->json('detail') ?? 'Could not delete the API key.');
        return redirect('/platform')->with('success', 'API key deleted.');
    }

    public function createWebhook(Request $r)
    {
        if ($g = $this->guard($r)) return $g;
        $r->validate(['url' => 'required|url|max:2048', 'events' => 'nullable|string|max:500']);
        $payload = ['url' => trim($r->input('url'))];
        if ($r->filled('events')) {
            $payload['events'] = array_values(array_filter(array_map('trim',
                explode(',', $r->input('events')))));
        }
        try {
            $res = $this->http($r)->post($this->api.'/api/webhooks', $payload);
        } catch (\Throwable) {
            return redirect('/platform')->with('error', 'Could not reach the Docwise API.');
        }
        if ($res->failed()) return redirect('/platform')->with('error', $res->json('detail') ?? 'Could not create the webhook.');
        return redirect('/platform')->with('success', 'Webhook created.');
    }

    public function deleteWebhook(Request $r, string $id)
    {
        if ($g = $this->guard($r)) return $g;
        try {
            $res = $this->http($r)->delete($this->api.'/api/webhooks/'.$id);
        } catch (\Throwable) {
            return redirect('/platform')->with('error', 'Could not reach the Docwise API.');
        }
        if ($res->failed()) return redirect('/platform')->with('error', $res->json('detail') ?? 'Could not delete the webhook.');
        return redirect('/platform')->with('success', 'Webhook deleted.');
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
