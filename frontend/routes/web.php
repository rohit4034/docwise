<?php
use App\Http\Controllers\DocwiseController;
use Illuminate\Support\Facades\Route;
Route::get('/', [DocwiseController::class, 'home']);
Route::post('/upload', [DocwiseController::class, 'upload']);
Route::post('/ask', [DocwiseController::class, 'ask']);
Route::post('/share/{doc}', [DocwiseController::class, 'share']);
Route::get('/s/{token}', [DocwiseController::class, 'shared']);
Route::post('/s/{token}/ask', [DocwiseController::class, 'askShared']);
