@extends('layout')
@section('title','Evals — Docwise')
@section('content')
<div class="card">
  <h2>Evals</h2>
  <p class="meta" style="margin-top:0">Answer quality, measured — 74-question golden set: retrieval recall, citation precision, abstention, per-category pass rates, regression gate and run trend. Failures are listed, not hidden.</p>
  @if($error ?? null)<p class="meta">Evals unavailable: {{ $error }}</p>@endif
</div>
@if(empty($error))
  @forelse($sections as $section)
    <div class="card">
      <h2>{{ $section['title'] }}</h2>
      @include('partials.data_table', ['section' => $section, 'empty' => 'No eval runs yet.'])
    </div>
  @empty
    <div class="card"><p class="meta">No eval runs yet.</p></div>
  @endforelse
@endif
{{-- Self-learning review queue (docs/EVAL_HARNESS.md). Renders when the
     controller passes $reviewQueue from GET /api/evals/review
     (admin/super_admin only); until then it explains where the queue
     lives instead of pretending to be empty. Approvals are API calls
     so every decision is audit-logged server-side. --}}
<div class="card">
  <h2>Review queue — learned candidates &amp; threshold proposals</h2>
  @if(!empty($reviewQueue))
    @php
      $pendingCandidates = collect($reviewQueue['candidates'] ?? [])->where('status', 'pending');
      $pendingProposals = collect($reviewQueue['threshold_proposals'] ?? [])->where('status', 'pending');
    @endphp
    <p class="meta" style="margin-top:0">{{ $pendingCandidates->count() }} candidate(s) and {{ $pendingProposals->count() }} threshold proposal(s) awaiting human review. Nothing is promoted or re-thresholded automatically.</p>
    @foreach($pendingCandidates as $cand)
      <p class="meta">
        <strong>{{ $cand['id'] }}</strong>
        [{{ $cand['category'] }} / {{ $cand['attribution'] }}]
        {{ $cand['row']['q'] ?? '' }}
        — expected: {{ $cand['row']['expect'] ?? 'abstain' }}
        ({{ implode(', ', $cand['reasons'] ?? []) }})
      </p>
    @endforeach
    @foreach($pendingProposals as $prop)
      <p class="meta">
        <strong>{{ $prop['id'] }}</strong>
        {{ $prop['metric'] }} floor {{ $prop['current_floor'] }} → {{ $prop['proposed_floor'] }}
        — {{ $prop['rationale'] }}
      </p>
    @endforeach
    @if($pendingCandidates->isEmpty() && $pendingProposals->isEmpty())
      <p class="meta">Queue is clear.</p>
    @endif
  @else
    <p class="meta" style="margin-top:0">Failures, abstentions and grader disagreements are mined into a human review queue by the harness (<code>scripts/run_harness.py</code>). Admins list and decide them via <code>GET /api/evals/review</code> and <code>POST /api/evals/review/candidates/{id}/approve|reject</code> (threshold proposals likewise under <code>/thresholds/</code>); every decision is audit-logged. Approved candidates are verified before promotion to the golden set.</p>
  @endif
</div>
@endsection
