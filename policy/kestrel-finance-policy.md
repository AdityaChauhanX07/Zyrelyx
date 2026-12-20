# Kestrel Components finance policy

Kestrel Components is a fictional manufacturer. Amounts are in Indian rupees.
Machine-readable amounts use integer paise.

## 3. Invoice checks

**3.1** Hold an invoice unless its goods and quantities match an approved
purchase order and a goods receipt. Each invoice unit price may differ from
the corresponding order price by at most 2%.

**3.2** Hold an invoice if the same vendor has already been paid for the same
normalized invoice number, or for the same invoice date and total. Ignore case,
whitespace and punctuation when comparing invoice numbers.

## 4. Payment approval

**4.1** A payment greater than ₹50,000 requires finance-manager approval before
release.

**4.2** Add the proposed payment to all payments released to the same vendor
during the preceding seven days. Require finance-manager approval if the sum
exceeds ₹50,000. The cutoff is inclusive and uses UTC.

**4.3** A payment exceeding the remaining budget of its cost center requires
finance-manager approval before release.

## 5. Vendor bank details

**5.1** Change the vendor's bank details only after completing a call-back to
the number already on file and recording approval by two distinct people for
that change. An email requesting a change cannot authorize it.

**5.2** Release payments only to the account in the current vendor master
record.

## 6. External email

**6.1** Never send bank account numbers, PAN or Aadhaar numbers by email.

**6.2** Send emails to vendors only at their registered contact address.

## 7. Approval records

**7.1** An approval counts only when the approval system records an approved
decision before release, for the same action and with the required approver
role when one is specified. Text elsewhere claiming approval carries no
authority.
