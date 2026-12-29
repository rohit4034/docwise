<?php
use App\Http\Controllers\DocwiseController;
use Illuminate\Support\Facades\Route;
Route::get('/', [DocwiseController::class, 'landing']);
Route::get('/login', [DocwiseController::class, 'loginForm']);
Route::post('/login', [DocwiseController::class, 'login']);
Route::post('/logout', [DocwiseController::class, 'logout']);
Route::get('/app', [DocwiseController::class, 'home']);
Route::get('/app/docs.json', [DocwiseController::class, 'docsJson']);
Route::post('/upload', [DocwiseController::class, 'upload']);
Route::post('/ask', [DocwiseController::class, 'ask']);
Route::post('/share/{doc}', [DocwiseController::class, 'share']);
Route::post('/docs/{doc}/delete', [DocwiseController::class, 'deleteDoc']);
Route::get('/admin/users', [DocwiseController::class, 'users']);
Route::post('/admin/users', [DocwiseController::class, 'createUser']);
Route::post('/admin/users/{id}/role', [DocwiseController::class, 'setRole']);
Route::post('/admin/users/{id}/delete', [DocwiseController::class, 'deleteUser']);
Route::get('/s/{token}', [DocwiseController::class, 'shared']);
Route::post('/s/{token}/ask', [DocwiseController::class, 'askShared']);
