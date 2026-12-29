<?php
namespace App\Http\Controllers;

use Illuminate\Http\Request;
use Illuminate\Support\Facades\Http;

class DocwiseController extends Controller
{
    private string $api;
    public function __construct() { $this->api = env('DOCWISE_API', 'http://api:8000'); }

    private function tenant(Request $r): string
    {
        return $r->session()->get('tenant', 'demo');
    }

    public function home(Request $r)
    {
        try {
            $docs = Http::timeout(5)->withHeaders(['X-Tenant-Key' => $this->tenant($r)])
                ->get($this->api.'/api/docs')->json() ?? [];
        } catch (\Throwable) {
            $docs = [];
        }
        $signals = [];
        foreach ($docs as $d) {
            try {
                $signals[$d['doc_id']] = Http::timeout(5)->withHeaders(['X-Tenant-Key' => $this->tenant($r)])
                    ->get($this->api.'/api/docs/'.$d['doc_id'].'/signals')->json() ?? [];
            } catch (\Throwable) {
                $signals[$d['doc_id']] = [];
            }
        }
        return view('home', ['docs' => $docs, 'signals' => $signals,
                             'answer' => session('answer'), 'share' => session('share')]);
    }

    public function upload(Request $r)
    {
        $r->validate(['file' => 'required|file|max:20480']);
        $f = $r->file('file');
        Http::withHeaders(['X-Tenant-Key' => $this->tenant($r)])
            ->attach('file', file_get_contents($f->getRealPath()), $f->getClientOriginalName())
            ->post($this->api.'/api/docs/upload');
        return redirect('/');
    }

    public function ask(Request $r)
    {
        $res = Http::withHeaders(['X-Tenant-Key' => $this->tenant($r)])
            ->post($this->api.'/api/ask', ['question' => $r->input('question'),
                                           'doc_id' => $r->input('doc_id') ?: null])->json();
        return redirect('/')->with('answer', $res);
    }

    public function share(Request $r, string $doc)
    {
        $res = Http::withHeaders(['X-Tenant-Key' => $this->tenant($r)])
            ->post($this->api.'/api/docs/'.$doc.'/share')->json();
        return redirect('/')->with('share', url('/s/'.($res['token'] ?? '')));
    }

    public function shared(string $token)
    {
        $doc = Http::get($this->api.'/api/shared/'.$token);
        abort_if($doc->failed(), 404);
        return view('shared', ['doc' => $doc->json(), 'token' => $token,
                               'answer' => session('answer')]);
    }

    public function askShared(Request $r, string $token)
    {
        $res = Http::post($this->api.'/api/shared/'.$token.'/ask',
            ['question' => $r->input('question'),
             'viewer' => $r->input('viewer', 'viewer')])->json();
        return redirect('/s/'.$token)->with('answer', $res);
    }
}
