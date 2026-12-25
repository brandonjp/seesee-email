<?php
/** Remove the saved URL and API key when the plugin is deleted. */

defined('WP_UNINSTALL_PLUGIN') || exit;

delete_option('seesee_email_log');
