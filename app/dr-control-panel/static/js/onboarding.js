(function() {
    'use strict';

    // --- Validation Patterns ---
    var APP_ID_PATTERN = /^[a-z0-9][a-z0-9\-_]{0,63}$/;
    var EMAIL_PATTERN = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;
    var MAX_FILE_SIZE = 10 * 1024 * 1024;

    // --- Wizard State ---
    var currentStep = 1;
    var totalSteps = 4;
    var stepperItems = document.querySelectorAll('.wizard-step');
    var panels = document.querySelectorAll('.wizard-panel');

    // --- Helpers ---
    function showError(fieldId, message) {
        var errorEl = document.getElementById(fieldId + '-error');
        var inputEl = document.getElementById(fieldId);
        if (errorEl) { errorEl.textContent = message; errorEl.classList.add('visible'); }
        if (inputEl) { inputEl.classList.add('input-error'); }
    }

    function clearAllErrors() {
        document.querySelectorAll('.field-error').forEach(function(el) {
            el.textContent = ''; el.classList.remove('visible');
        });
        document.querySelectorAll('.input-error').forEach(function(el) {
            el.classList.remove('input-error');
        });
    }

    // --- Wizard Navigation ---
    function goToStep(step) {
        if (step < 1 || step > totalSteps) return;
        currentStep = step;
        panels.forEach(function(panel) {
            panel.classList.toggle('active', parseInt(panel.dataset.panel) === step);
        });
        stepperItems.forEach(function(item) {
            var s = parseInt(item.dataset.step);
            item.classList.remove('active', 'completed');
            if (s === step) item.classList.add('active');
            else if (s < step) {
                item.classList.add('completed');
                item.querySelector('.step-circle').innerHTML = '&#10003;';
            } else {
                item.querySelector('.step-circle').textContent = s;
            }
        });
        document.querySelector('.wizard-stepper').scrollIntoView({ behavior: 'smooth', block: 'start' });
    }

    // --- Provider-driven conditional fields ---
    var IAC_CONFIG = {
        terraform: { label: 'S3 Bucket Name', hint: 'S3 bucket storing Terraform state.', placeholder: 'my-tf-state-bucket' },
        terraform_cloud: { label: 'TFC Workspace', hint: 'Terraform Cloud workspace name.', placeholder: 'my-app-workspace' },
        cf: { label: 'Stack ARN', hint: 'CloudFormation stack ARN.', placeholder: 'arn:aws:cloudformation:...' },
        cdk: { label: 'Stack ARN', hint: 'CDK/CloudFormation stack ARN.', placeholder: 'arn:aws:cloudformation:...' }
    };

    function updateConditionalFields(providerSelectId) {
        var value = document.getElementById(providerSelectId).value;
        document.querySelectorAll('.conditional-field[data-provider="' + providerSelectId + '"]').forEach(function(el) {
            var showWhen = el.dataset.showWhen.split(',');
            if (showWhen.indexOf(value) >= 0) {
                el.style.display = 'block';
                el.classList.add('visible');
            } else {
                el.style.display = 'none';
                el.classList.remove('visible');
                var input = el.querySelector('input');
                if (input) input.value = '';
            }
        });
    }

    function updateIaCLocationFields() {
        var provider = document.getElementById('iac_provider').value;
        var primaryGroup = document.getElementById('iac-primary-group');
        var secondaryGroup = document.getElementById('iac-secondary-group');

        if (!provider) {
            primaryGroup.style.display = 'none';
            secondaryGroup.style.display = 'none';
            return;
        }

        var config = IAC_CONFIG[provider] || { label: 'Location', hint: '', placeholder: '' };
        primaryGroup.style.display = 'block';
        secondaryGroup.style.display = 'block';

        document.getElementById('iac_primary_location-label').innerHTML =
            config.label + ' (Primary) <span class="field-required" aria-hidden="true">*</span>';
        document.getElementById('iac_primary_location-hint').textContent = config.hint;
        document.getElementById('iac_primary_location').placeholder = config.placeholder;

        document.getElementById('iac_secondary_location-label').textContent = config.label + ' (DR)';
        document.getElementById('iac_secondary_location-hint').textContent = 'Optional. ' + config.hint;
        document.getElementById('iac_secondary_location').placeholder = config.placeholder;
    }

    document.getElementById('git_provider').addEventListener('change', function() {
        updateConditionalFields('git_provider');
    });
    document.getElementById('iac_provider').addEventListener('change', function() {
        updateConditionalFields('iac_provider');
        updateIaCLocationFields();
    });

    // --- Per-Step Validation ---
    function validateStep(step) {
        clearAllErrors();
        var valid = true;

        if (step === 1) {
            var appId = document.getElementById('app_id').value.trim();
            if (!appId) { showError('app_id', 'Application ID is required.'); valid = false; }
            else if (!APP_ID_PATTERN.test(appId)) { showError('app_id', 'Lowercase alphanumeric, hyphens, underscores only.'); valid = false; }

            var bu = document.getElementById('business_unit').value.trim();
            if (!bu) { showError('business_unit', 'Business Unit is required.'); valid = false; }
        }

        if (step === 2) {
            var gitProv = document.getElementById('git_provider').value;
            if (!gitProv) { showError('git_provider', 'Git provider is required.'); valid = false; }

            if (gitProv === 'github' || gitProv === 'ado') {
                if (!document.getElementById('git_org').value.trim()) {
                    showError('git_org', 'Organization is required for ' + (gitProv === 'github' ? 'GitHub' : 'Azure DevOps') + '.');
                    valid = false;
                }
            }
            if (gitProv === 'gitlab') {
                if (!document.getElementById('gitlab_base_url').value.trim()) {
                    showError('gitlab_base_url', 'GitLab base URL is required.'); valid = false;
                }
            }
            if (gitProv === 'ado') {
                if (!document.getElementById('ado_project').value.trim()) {
                    showError('ado_project', 'ADO Project is required.'); valid = false;
                }
            }

            if (!document.getElementById('git_primary_repo').value.trim()) {
                showError('git_primary_repo', 'Primary repository is required.'); valid = false;
            }

            var iacProv = document.getElementById('iac_provider').value;
            if (!iacProv) { showError('iac_provider', 'IaC provider is required.'); valid = false; }

            if (iacProv === 'terraform_cloud') {
                if (!document.getElementById('tf_organization').value.trim()) {
                    showError('tf_organization', 'TF Organization is required for Terraform Cloud.'); valid = false;
                }
            }

            if (iacProv && !document.getElementById('iac_primary_location').value.trim()) {
                showError('iac_primary_location', 'Primary location is required.'); valid = false;
            }
        }

        if (step === 3) {
            var primaryRegion = document.getElementById('primary_region').value;
            var drRegion = document.getElementById('dr_region').value;
            if (!primaryRegion) { showError('primary_region', 'Primary Region is required.'); valid = false; }
            if (!drRegion) { showError('dr_region', 'DR Region is required.'); valid = false; }
            if (primaryRegion && drRegion && primaryRegion === drRegion) {
                showError('dr_region', 'Must be different from Primary Region.'); valid = false;
            }

            var rpoValue = document.getElementById('rpo_hours').value.trim();
            if (!rpoValue) { showError('rpo_hours', 'RPO Hours is required.'); valid = false; }
            else {
                var rpoNum = parseInt(rpoValue, 10);
                if (isNaN(rpoNum) || rpoNum < 1 || rpoNum > 8760) {
                    showError('rpo_hours', 'Must be 1-8760.'); valid = false;
                }
            }

            var contactInputs = document.querySelectorAll('#contacts-list .contact-input');
            if (contactInputs.length > 20) { showError('contacts', 'Maximum 20 contacts allowed.'); valid = false; }
            else if (contactInputs.length > 0) {
                var allValid = true;
                contactInputs.forEach(function(input) {
                    var email = input.value.trim();
                    if (email && !EMAIL_PATTERN.test(email)) {
                        allValid = false; input.classList.add('input-error');
                    }
                });
                if (!allValid) { showError('contacts', 'Each contact must be a valid email.'); valid = false; }
            }
        }

        if (step === 4) {
            var fileInput = document.getElementById('mrdr_plan');
            if (!fileInput.files || fileInput.files.length === 0) {
                showError('mrdr_plan', 'MRDR Plan file is required.'); valid = false;
            } else {
                var file = fileInput.files[0];
                if (!file.name.toLowerCase().endsWith('.xlsx')) { showError('mrdr_plan', 'Only .xlsx accepted.'); valid = false; }
                else if (file.size > MAX_FILE_SIZE) { showError('mrdr_plan', 'File exceeds 10 MB.'); valid = false; }
            }
        }

        if (!valid) {
            var firstErr = document.querySelector('.wizard-panel.active .field-error.visible');
            if (firstErr) firstErr.scrollIntoView({ behavior: 'smooth', block: 'center' });
        }
        return valid;
    }

    // --- Review Summary ---
    var PROVIDER_LABELS = {
        github: 'GitHub', gitlab: 'GitLab', ado: 'Azure DevOps',
        terraform: 'Terraform (S3)', terraform_cloud: 'Terraform Cloud',
        cf: 'CloudFormation', cdk: 'CDK'
    };

    function populateReview() {
        var gitProv = document.getElementById('git_provider').value;
        var iacProv = document.getElementById('iac_provider').value;

        var fields = [
            { label: 'Application ID', value: document.getElementById('app_id').value },
            { label: 'Business Unit', value: document.getElementById('business_unit').value },
            { label: 'Sub Application', value: document.getElementById('sub_app').value || null },
            { label: 'Git Provider', value: PROVIDER_LABELS[gitProv] || gitProv },
            { label: 'Primary Repo', value: document.getElementById('git_primary_repo').value },
            { label: 'DR Repo', value: document.getElementById('git_dr_repo').value || null },
        ];
        if (gitProv === 'github' || gitProv === 'ado')
            fields.push({ label: 'Git Org', value: document.getElementById('git_org').value });
        if (gitProv === 'gitlab')
            fields.push({ label: 'GitLab URL', value: document.getElementById('gitlab_base_url').value });
        if (gitProv === 'ado')
            fields.push({ label: 'ADO Project', value: document.getElementById('ado_project').value });

        fields.push({ label: 'IaC Provider', value: PROVIDER_LABELS[iacProv] || iacProv });
        if (iacProv === 'terraform_cloud')
            fields.push({ label: 'TF Organization', value: document.getElementById('tf_organization').value });

        var iacLabel = IAC_CONFIG[iacProv] ? IAC_CONFIG[iacProv].label : 'Location';
        fields.push({ label: iacLabel + ' (Primary)', value: document.getElementById('iac_primary_location').value });
        var secLoc = document.getElementById('iac_secondary_location').value;
        if (secLoc) fields.push({ label: iacLabel + ' (DR)', value: secLoc });

        fields.push({ label: 'Primary Region', value: document.getElementById('primary_region').value });
        fields.push({ label: 'DR Region', value: document.getElementById('dr_region').value });
        fields.push({ label: 'RPO Hours', value: document.getElementById('rpo_hours').value });

        var contacts = [];
        document.querySelectorAll('#contacts-list .contact-input').forEach(function(input) {
            if (input.value.trim()) contacts.push(input.value.trim());
        });
        fields.push({ label: 'Approval Contacts', value: contacts.join(', ') });

        var html = '';
        fields.forEach(function(f) {
            var cls = f.value ? 'review-value' : 'review-value review-muted';
            html += '<div class="review-item"><span class="review-label">' + f.label +
                '</span><span class="' + cls + '">' + (f.value || 'Not set') + '</span></div>';
        });
        document.getElementById('review-summary').innerHTML = html;
    }

    // --- Button Wiring ---
    document.getElementById('btn-next-1').addEventListener('click', function() {
        if (validateStep(1)) goToStep(2);
    });
    document.getElementById('btn-next-2').addEventListener('click', function() {
        if (validateStep(2)) goToStep(3);
    });
    document.getElementById('btn-next-3').addEventListener('click', function() {
        if (validateStep(3)) { populateReview(); goToStep(4); }
    });
    document.getElementById('btn-prev-2').addEventListener('click', function() { goToStep(1); });
    document.getElementById('btn-prev-3').addEventListener('click', function() { goToStep(2); });
    document.getElementById('btn-prev-4').addEventListener('click', function() { goToStep(3); });

    // --- Contacts: Add/Remove ---
    var contactsList = document.getElementById('contacts-list');
    var addContactBtn = document.getElementById('btn-add-contact');
    var MAX_CONTACTS = 20;

    function getContactRows() { return contactsList.querySelectorAll('.contact-row'); }

    function updateRemoveButtons() {
        var rows = getContactRows();
        rows.forEach(function(row) {
            row.querySelector('.btn-remove-contact').disabled = (rows.length <= 1);
        });
        addContactBtn.disabled = (rows.length >= MAX_CONTACTS);
    }

    addContactBtn.addEventListener('click', function() {
        var rows = getContactRows();
        if (rows.length >= MAX_CONTACTS) return;
        var newRow = document.createElement('div');
        newRow.className = 'contact-row';
        newRow.innerHTML =
            '<input type="email" name="approval_contacts" class="form-input contact-input" ' +
            'placeholder="contact@example.com" required aria-label="Approval contact email ' +
            (rows.length + 1) + '">' +
            '<button type="button" class="btn-remove-contact" aria-label="Remove" title="Remove">&times;</button>';
        contactsList.appendChild(newRow);
        updateRemoveButtons();
        newRow.querySelector('.contact-input').focus();
    });

    contactsList.addEventListener('click', function(e) {
        var btn = e.target.closest('.btn-remove-contact');
        if (btn && getContactRows().length > 1) {
            btn.closest('.contact-row').remove();
            updateRemoveButtons();
        }
    });

    // --- Drag & Drop File Upload ---
    var dropzone = document.getElementById('dropzone');
    var fileInput = document.getElementById('mrdr_plan');
    var dropzoneEmpty = document.getElementById('dropzone-empty');
    var dropzoneFilled = document.getElementById('dropzone-filled');
    var dropzoneFilename = document.getElementById('dropzone-filename');
    var dropzoneFilesize = document.getElementById('dropzone-filesize');
    var btnRemoveFile = document.getElementById('btn-remove-file');

    function formatFileSize(bytes) {
        if (bytes < 1024) return bytes + ' B';
        if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(1) + ' KB';
        return (bytes / (1024 * 1024)).toFixed(1) + ' MB';
    }

    function showFileSelected(file) {
        dropzoneFilename.textContent = file.name;
        dropzoneFilesize.textContent = formatFileSize(file.size);
        dropzoneEmpty.style.display = 'none';
        dropzoneFilled.style.display = 'flex';
        dropzone.classList.add('has-file');
        clearAllErrors();
    }

    function clearFileSelection() {
        fileInput.value = '';
        dropzoneEmpty.style.display = 'flex';
        dropzoneFilled.style.display = 'none';
        dropzone.classList.remove('has-file');
    }

    dropzone.addEventListener('click', function(e) {
        if (e.target === btnRemoveFile || e.target.closest('.btn-remove-file')) return;
        if (!dropzone.classList.contains('has-file')) fileInput.click();
    });

    dropzone.addEventListener('keydown', function(e) {
        if ((e.key === 'Enter' || e.key === ' ') && !dropzone.classList.contains('has-file')) {
            e.preventDefault(); fileInput.click();
        }
    });

    fileInput.addEventListener('change', function() {
        if (fileInput.files && fileInput.files.length > 0) showFileSelected(fileInput.files[0]);
    });

    btnRemoveFile.addEventListener('click', function(e) { e.stopPropagation(); clearFileSelection(); });

    dropzone.addEventListener('dragover', function(e) {
        e.preventDefault();
        if (!dropzone.classList.contains('has-file')) dropzone.classList.add('drag-over');
    });
    dropzone.addEventListener('dragleave', function() { dropzone.classList.remove('drag-over'); });
    dropzone.addEventListener('drop', function(e) {
        e.preventDefault();
        dropzone.classList.remove('drag-over');
        if (dropzone.classList.contains('has-file')) return;
        var files = e.dataTransfer.files;
        if (files.length > 0) {
            var dt = new DataTransfer();
            dt.items.add(files[0]);
            fileInput.files = dt.files;
            showFileSelected(files[0]);
        }
    });

    // --- Form Submission ---
    var form = document.getElementById('onboarding-form');
    var submitBtn = document.getElementById('btn-submit');

    form.addEventListener('htmx:confirm', function(e) {
        if (!validateStep(4)) e.preventDefault();
    });
    form.addEventListener('htmx:beforeRequest', function() {
        submitBtn.classList.add('is-loading');
        submitBtn.disabled = true;
    });
    form.addEventListener('htmx:afterRequest', function() {
        submitBtn.classList.remove('is-loading');
        submitBtn.disabled = false;
    });
})();
