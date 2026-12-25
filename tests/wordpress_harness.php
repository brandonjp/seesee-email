<?php
/**
 * Runs the WordPress plugin against stand-ins for the WordPress functions it uses.
 * Prints what the plugin would send. Called by tests/test_wordpress.py.
 */
define('ABSPATH', __DIR__);
$options = ['admin_email' => 'site@example.com', 'seesee_email_log' => ['url' => 'https://s.example/', 'key' => 'ss_x', 'content' => $argv[2] ?? 'full']];
$hooks = $sent = [];
function get_option($name, $default = false) { global $options; return $options[$name] ?? $default; }
function untrailingslashit($value) { return rtrim($value, '/'); }
function wp_strip_all_tags($value) { return trim(strip_tags($value)); }
function wp_json_encode($value, $flags = 0) { return json_encode($value, $flags); }
function wp_remote_post($url, $args) { global $sent; $sent[] = ['url' => $url, 'body' => json_decode($args['body'], true), 'redirection' => $args['redirection'] ?? 5]; return []; }
function add_action($name, $callback) { global $hooks; $hooks[$name] = $callback; }
function add_filter($name, $callback) {}
function plugin_basename($file) { return basename($file); }
function esc_url_raw($url, $protocols) { return preg_match('#^https?://#', $url) ? $url : ''; }
function add_settings_error() {}
function __($text) { return $text; }

class FakeMailer {
    public $Subject = 'Hi', $Body = '<p>Hello</p>', $AltBody = '', $From = 'shop@example.com', $FromName = 'Shop', $ContentType = 'text/html';
    function getCcAddresses() { return [['cc@example.com', '']]; }
    function getBccAddresses() { return []; }
    function getLastMessageID() { return '<1@example.com>'; }
}
class FakeError {
    function get_error_message() { return 'SMTP connect() failed'; }
    function get_error_data() { return ['to' => ['a@example.com'], 'subject' => '', 'message' => "bad \xff byte", 'headers' => []]; }
}

if ('hook' === $argv[1]) {
    // examples/wordpress-hook.php reads constants
    define('SEESEE_URL', 'https://s.example');
    define('SEESEE_API_KEY', 'ss_x');
    require __DIR__ . '/../examples/wordpress-hook.php';
} else {
    require __DIR__ . '/../integrations/wordpress/seesee-email-log/seesee-email-log.php';
}
$GLOBALS['phpmailer'] = new FakeMailer();
$hooks['wp_mail_succeeded'](['to' => ['a@example.com'], 'subject' => 'Hi', 'message' => '<p>Hello</p>', 'headers' => []]);
$hooks['wp_mail_failed'](new FakeError());
$result = ['sent' => $sent];
if ('plugin' === $argv[1]) {
    $result['kept_key'] = \SeeSee\EmailLog\sanitize(['url' => 'https://n.example/', 'key' => ''])['key'];
    $result['bad_url'] = \SeeSee\EmailLog\sanitize(['url' => 'javascript:alert(1)', 'key' => 'ss_new'])['url'];
}
echo json_encode($result);
