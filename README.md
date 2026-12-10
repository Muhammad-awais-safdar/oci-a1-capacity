# oci-a1-capacity-retry
# OCI A1 capacity retry

This GitHub Actions workflow checks the OCI Resource Manager stack every five
minutes. When a validated plan can be applied, it submits the Apply job to
create the configured instance. If OCI reports an A1 capacity error, the
workflow retries on a later run.

## Setup

Add these GitHub Actions secrets to the repository:

- `OCI_USER_OCID`
- `OCI_FINGERPRINT`
- `OCI_TENANCY_OCID`
- `OCI_PRIVATE_KEY`
- `OCI_KEY_PASSPHRASE` (only if the private key is encrypted)

Apply is enabled by default. Set the repository Actions variable
`OCI_ENABLE_APPLY` to `false` to disable instance creation. A successful apply
or an already-existing instance stops further attempts. Non-capacity errors and
the configured maximum number of attempts also stop retries for manual review.
