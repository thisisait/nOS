<?php

declare(strict_types=1);

// Loaded by vendor/autoload.php (composer autoload.files), so every CLI entry gets it.
// A CLI's stdout is its output: PHP 8.6 prints a vendor deprecation (guzzlehttp/promises
// Is.php) there and corrupted the JSON tests and bin/*.php callers parse. Notices go to stderr.
if (PHP_SAPI === 'cli' && !in_array(strtolower((string) ini_get('display_errors')), ['', '0', 'off', 'stderr'], true)) {
	ini_set('display_errors', 'stderr');
}
