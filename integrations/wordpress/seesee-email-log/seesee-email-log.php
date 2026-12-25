<?php
/**
 * Plugin Name:       SeeSee Email Log
 * Description:       Sends a copy of every email this site sends to your own SeeSee server, so you can see what went out and what failed.
 * Version:           0.1.0
 * Requires at least: 5.9
 * Requires PHP:      7.4
 * License:           MIT
 * Text Domain:       seesee-email-log
 */

namespace SeeSee\EmailLog;

defined('ABSPATH') || exit;

const OPTION = 'seesee_email_log';
const PAGE   = 'seesee-email-log';

/**
 * The settings in use. Constants in wp-config.php win over the settings page, which keeps
 * the key out of the database.
 */
function settings(): array
{
    $saved = get_option(OPTION, []);
    $settings = array_merge(
        ['url' => '', 'key' => '', 'content' => 'full'],
        is_array($saved) ? $saved : []
    );
    if (defined('SEESEE_URL')) {
        $settings['url'] = (string) SEESEE_URL;
    }
    if (defined('SEESEE_API_KEY')) {
        $settings['key'] = (string) SEESEE_API_KEY;
    }
    $settings['url'] = untrailingslashit($settings['url']);
    return $settings;
}

/**
 * Turn what WordPress knows about an email into a SeeSee log entry.
 *
 * WordPress hands its hooks the custom headers only; From, Cc, and Bcc are gone by then.
 * They are read from PHPMailer, if PHPMailer is what sent this email.
 */
function build_entry(array $mail, string $status, string $content): array
{
    $to       = array_values(array_filter(array_map('strval', (array) ($mail['to'] ?? []))));
    $subject  = (string) ($mail['subject'] ?? '');
    $message  = (string) ($mail['message'] ?? '');
    $from     = (string) get_option('admin_email');
    $is_html  = $message !== wp_strip_all_tags($message);
    $alt_text = '';
    $entry    = ['status' => $status, 'provider' => 'wp_mail'];

    $mailer = $GLOBALS['phpmailer'] ?? null;
    if (is_object($mailer) && isset($mailer->Subject, $mailer->Body)
        && $mailer->Subject === $subject && $mailer->Body === $message) {
        $from     = $mailer->FromName ? "{$mailer->FromName} <{$mailer->From}>" : $mailer->From;
        $is_html  = 'text/plain' !== $mailer->ContentType;
        $alt_text = (string) $mailer->AltBody;
        $first    = static fn (array $address): string => (string) $address[0];
        $entry['cc']  = array_map($first, $mailer->getCcAddresses());
        $entry['bcc'] = array_map($first, $mailer->getBccAddresses());
        $entry['provider_message_id'] = $mailer->getLastMessageID() ?: null;
    }

    $entry += [
        'to'      => $to ?: ['unknown'],
        'from'    => $from ?: 'unknown',
        // SeeSee needs a subject
        'subject' => '' !== $subject ? $subject : '(no subject)',
    ];
    if ('none' !== $content) {
        if ($is_html && 'full' === $content) {
            $entry['body_html'] = $message;
        }
        $entry['body_text'] = $is_html ? ($alt_text ?: wp_strip_all_tags($message)) : $message;
    }
    return $entry;
}

/** Send one entry. Returns the response, or null if the plugin is not set up yet. */
function send(array $entry, bool $wait = false)
{
    $settings = settings();
    if ('' === $settings['url'] || '' === $settings['key']) {
        return null;
    }
    return wp_remote_post($settings['url'] . '/api/v1/log', [
        'headers'     => [
            'Authorization' => 'Bearer ' . $settings['key'],
            'Content-Type'  => 'application/json',
        ],
        'body'        => wp_json_encode($entry, JSON_INVALID_UTF8_SUBSTITUTE),
        'blocking'    => $wait,
        'timeout'     => $wait ? 10 : 2,
        // Never carry the key to another address
        'redirection' => 0,
    ]);
}

add_action('wp_mail_succeeded', static function ($mail): void {
    send(build_entry((array) $mail, 'sent', settings()['content']));
});

add_action('wp_mail_failed', static function ($error): void {
    $entry = build_entry((array) $error->get_error_data(), 'failed', settings()['content']);
    $entry['error_message'] = $error->get_error_message();
    send($entry);
});

// ---------------------------------------------------------------------------
// Settings → SeeSee
// ---------------------------------------------------------------------------

/** Clean the submitted settings. An empty key field keeps the saved key. */
function sanitize($input): array
{
    $input = (array) $input;
    $saved = (array) get_option(OPTION, []);
    $key   = trim((string) ($input['key'] ?? ''));
    $clean = [
        'url'     => untrailingslashit(esc_url_raw(trim((string) ($input['url'] ?? '')), ['http', 'https'])),
        'key'     => '' !== $key ? $key : (string) ($saved['key'] ?? ''),
        'content' => in_array($input['content'] ?? '', ['full', 'text', 'none'], true) ? $input['content'] : 'full',
    ];
    if ('' !== $key && 0 !== strpos($key, 'ss_')) {
        add_settings_error(OPTION, 'key', __('A SeeSee API key starts with ss_. The key was not changed.', 'seesee-email-log'));
        $clean['key'] = (string) ($saved['key'] ?? '');
    }
    return $clean;
}

add_action('admin_init', static function (): void {
    register_setting(PAGE, OPTION, ['type' => 'array', 'sanitize_callback' => __NAMESPACE__ . '\sanitize']);
});

add_action('admin_menu', static function (): void {
    add_options_page('SeeSee', 'SeeSee', 'manage_options', PAGE, __NAMESPACE__ . '\render_page');
});

add_filter('plugin_action_links_' . plugin_basename(__FILE__), static function (array $links): array {
    $url = admin_url('options-general.php?page=' . PAGE);
    array_unshift($links, '<a href="' . esc_url($url) . '">' . esc_html__('Settings', 'seesee-email-log') . '</a>');
    return $links;
});

/** Log a test entry and describe the result: [worked, message]. */
function test_connection(): array
{
    $response = send([
        'to'        => [(string) get_option('admin_email')],
        'from'      => (string) get_option('admin_email'),
        'subject'   => 'SeeSee test entry',
        'body_text' => 'If you can read this in SeeSee, the connection works. No email was sent.',
        'status'    => 'sent',
        'provider'  => 'wp_mail',
    ], true);
    if (null === $response) {
        return [false, __('Save a URL and an API key first.', 'seesee-email-log')];
    }
    if (is_wp_error($response)) {
        return [false, sprintf(__('SeeSee did not answer: %s', 'seesee-email-log'), $response->get_error_message())];
    }
    $code = (int) wp_remote_retrieve_response_code($response);
    if (201 === $code) {
        return [true, __('It works. Look for “SeeSee test entry” in SeeSee.', 'seesee-email-log')];
    }
    if (401 === $code) {
        return [false, __('SeeSee refused the API key. Use a key from the app’s page in SeeSee.', 'seesee-email-log')];
    }
    return [false, sprintf(__('Unexpected answer (HTTP %d). Check the URL.', 'seesee-email-log'), $code)];
}

function render_page(): void
{
    if (! current_user_can('manage_options')) {
        return;
    }
    $settings = settings();
    $result   = null;
    if (isset($_POST['seesee_test'])) {
        check_admin_referer('seesee_test');
        $result = test_connection();
    }
    $choices = [
        'full' => __('Everything, HTML and text', 'seesee-email-log'),
        'text' => __('Text only', 'seesee-email-log'),
        'none' => __('No body: only addresses, subject, and status', 'seesee-email-log'),
    ];
    ?>
    <div class="wrap">
        <h1><?php esc_html_e('SeeSee Email Log', 'seesee-email-log'); ?></h1>
        <?php if ($result) : ?>
            <div class="notice notice-<?php echo $result[0] ? 'success' : 'error'; ?>"><p><?php echo esc_html($result[1]); ?></p></div>
        <?php endif; ?>
        <form method="post" action="options.php">
            <?php settings_fields(PAGE); ?>
            <table class="form-table" role="presentation">
                <tr>
                    <th scope="row"><label for="seesee-url"><?php esc_html_e('SeeSee URL', 'seesee-email-log'); ?></label></th>
                    <td><input id="seesee-url" class="regular-text" type="url" name="<?php echo esc_attr(OPTION); ?>[url]" value="<?php echo esc_attr($settings['url']); ?>" placeholder="https://seesee.example.com" <?php disabled(defined('SEESEE_URL')); ?>>
                    <?php if (defined('SEESEE_URL')) : ?><p class="description"><?php esc_html_e('Set in wp-config.php.', 'seesee-email-log'); ?></p><?php endif; ?></td>
                </tr>
                <tr>
                    <th scope="row"><label for="seesee-key"><?php esc_html_e('API key', 'seesee-email-log'); ?></label></th>
                    <td><input id="seesee-key" class="regular-text" type="password" name="<?php echo esc_attr(OPTION); ?>[key]" value="" autocomplete="off" placeholder="<?php echo esc_attr($settings['key'] ? __('Saved. Leave empty to keep it.', 'seesee-email-log') : 'ss_…'); ?>" <?php disabled(defined('SEESEE_API_KEY')); ?>>
                    <p class="description"><?php echo defined('SEESEE_API_KEY') ? esc_html__('Set in wp-config.php.', 'seesee-email-log') : esc_html__('From the app’s page in SeeSee. To keep it out of the database, define SEESEE_API_KEY in wp-config.php instead.', 'seesee-email-log'); ?></p></td>
                </tr>
                <tr>
                    <th scope="row"><label for="seesee-content"><?php esc_html_e('What to send', 'seesee-email-log'); ?></label></th>
                    <td><select id="seesee-content" name="<?php echo esc_attr(OPTION); ?>[content]">
                        <?php foreach ($choices as $value => $label) : ?>
                            <option value="<?php echo esc_attr($value); ?>" <?php selected($settings['content'], $value); ?>><?php echo esc_html($label); ?></option>
                        <?php endforeach; ?>
                    </select>
                    <p class="description"><?php esc_html_e('Email from this site can hold password reset links. Anybody who can read your SeeSee can read them, unless you choose “No body”.', 'seesee-email-log'); ?></p></td>
                </tr>
            </table>
            <?php submit_button(); ?>
        </form>
        <h2><?php esc_html_e('Test', 'seesee-email-log'); ?></h2>
        <form method="post">
            <?php wp_nonce_field('seesee_test'); ?>
            <p><?php esc_html_e('Adds a test entry to SeeSee with the saved settings. No email is sent.', 'seesee-email-log'); ?></p>
            <?php submit_button(__('Send test entry', 'seesee-email-log'), 'secondary', 'seesee_test', false); ?>
        </form>
    </div>
    <?php
}
