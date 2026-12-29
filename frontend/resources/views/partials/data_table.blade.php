{{-- Renders one normalised section (see DocwiseController::sections).
     Optional: $deleteBase (e.g. '/platform/api-keys') adds a delete form per row,
     $empty overrides the empty-state text. --}}
@php
  $fmt = function ($v, $col = '') {
      if ($v === null || $v === '') return '—';
      if (is_bool($v)) return $v ? 'Yes' : 'No';
      if (is_array($v)) {
          $flat = array_map(fn ($x) => is_array($x) ? json_encode($x) : (string) $x, $v);
          return implode(', ', $flat);
      }
      $s = (string) $v;
      // Never print a full credential from a list payload.
      if (preg_match('/(^|_)(key|token|secret|password)($|_)/i', (string) $col) && strlen($s) > 12) {
          return substr($s, 0, 8).'…';
      }
      return $s;
  };
  $label = fn ($k) => ucwords(str_replace(['_', '-'], ' ', (string) $k));
@endphp
@if($section['kind'] === 'scalar')
  <p style="margin:4px 0"><span class="serif" style="font-size:24px">{{ $fmt($section['value']) }}</span></p>
@elseif($section['kind'] === 'kv')
  @if(empty($section['value']))
    <p class="meta">{{ $empty ?? 'Nothing here yet.' }}</p>
  @else
    <div class="tablewrap"><table>
      @foreach($section['value'] as $k => $v)
        <tr><th style="width:38%">{{ $label($k) }}</th><td>{{ $fmt($v, $k) }}</td></tr>
      @endforeach
    </table></div>
  @endif
@elseif($section['kind'] === 'list')
  @if(empty($section['rows']))
    <p class="meta">{{ $empty ?? 'Nothing here yet.' }}</p>
  @else
    <div>@foreach($section['rows'] as $row)<span class="badge">{{ $fmt($row) }}</span>@endforeach</div>
  @endif
@else
  @if(empty($section['rows']))
    <p class="meta">{{ $empty ?? 'Nothing here yet.' }}</p>
  @else
    @php
      $cols = [];
      foreach ($section['rows'] as $row) {
          if (is_array($row)) $cols = array_merge($cols, array_keys($row));
      }
      $cols = array_slice(array_values(array_unique($cols)), 0, 8);
    @endphp
    <div class="tablewrap"><table>
      <tr>
        @foreach($cols as $col)<th>{{ $label($col) }}</th>@endforeach
        @isset($deleteBase)<th></th>@endisset
      </tr>
      @foreach($section['rows'] as $row)
        <tr>
          @foreach($cols as $col)
            <td>{{ is_array($row) ? $fmt($row[$col] ?? null, $col) : $fmt($row) }}</td>
          @endforeach
          @isset($deleteBase)
            @php $rowId = is_array($row) ? ($row['id'] ?? $row['key_id'] ?? $row['webhook_id'] ?? null) : null; @endphp
            <td>@if($rowId !== null)
              <form method="POST" action="{{ $deleteBase }}/{{ $rowId }}/delete"
                    onsubmit="return confirm('Delete this entry? It stops working immediately.')">
                @csrf<button class="danger" type="submit">Delete</button></form>
            @endif</td>
          @endisset
        </tr>
      @endforeach
    </table></div>
  @endif
@endif
