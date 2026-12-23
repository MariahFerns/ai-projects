// node --test tests/
// The card-data scanner decides whether an email may go anywhere near an LLM, so it gets the most tests.
// Card numbers here are the brands' public TEST numbers, not real cards.
import test from 'node:test';
import assert from 'node:assert/strict';
import { loadFunctions } from './helpers.mjs';

const { scanText, scanAll, luhnValid, brandOf } = loadFunctions('pan_scan.js', ['scanText', 'scanAll', 'luhnValid', 'brandOf']);

test('Luhn checksum', () => {
  assert.equal(luhnValid('4111111111111111'), true);
  assert.equal(luhnValid('4111111111111112'), false);
  assert.equal(luhnValid('378282246310005'), true);
});

test('brand ranges and lengths', () => {
  assert.equal(brandOf('4111111111111111'), 'visa');
  assert.equal(brandOf('5555555555554444'), 'mastercard');
  assert.equal(brandOf('2223003122003222'), 'mastercard');
  assert.equal(brandOf('378282246310005'), 'amex');
  assert.equal(brandOf('6011111111111117'), 'discover');
  assert.equal(brandOf('3530111333300000'), 'jcb');
  assert.equal(brandOf('6521000000000006'), 'discover');  // 65xx: Discover / RuPay co-brand range
  assert.equal(brandOf('9111111111111111'), null);
  assert.equal(brandOf('41111111111111'), null);            // Visa never has 14 digits
});

test('finds PANs written in the usual ways', () => {
  for (const s of [
    'Card 4111111111111111 declined',
    'card: 4111 1111 1111 1111.',
    'card 4111-1111-1111-1111',
    'Amex 3782 822463 10005',
    'csv row: 1043,5555555555554444,2026-01-03,49.90',
    '"6011111111111117"',
    'Card on file: 4111 1111\n1111 1111',       // split over two lines in an export
    'Card 4111.1111.1111.1111 written with dots',
    'PDF table cell: 4111  1111  1111  1111',    // double spaces
    'Amex 3782.822463.10005',
  ]) assert.equal(scanText(s).pan, 1, s);
});

test('counts several PANs', () => {
  assert.equal(scanText('4111111111111111\n5555555555554444\n378282246310005').pan, 3);
});

test('ignores masked and truncated numbers (allowed to be displayed)', () => {
  for (const s of [
    'Card 411111XXXXXX1111',
    'Card 411111******1111',
    'card ending 1111',
    '**** **** **** 1111',
    'BIN 411111, last four 1111',
  ]) assert.equal(scanText(s).pan, 0, s);
});

test('ignores ordinary numbers', () => {
  for (const s of [
    'Phone +91 00000 12345',  // not a real number (Indian mobiles start with 6-9)
    'Invoice 2026000123456789',          // 16 digits, fails Luhn/brand
    'Order 4111111111111112',            // Visa-shaped but fails Luhn
    'Ref 1234567890123',
    'Requirement 11.3.2 and 12.10.1',
    'Policy version 4.0.1 approved 2026-09-12',
    'account 00012345678901234567890',   // too long
    'Dates 2026.0112.3456.7890',          // 4-digit groups that fail Luhn/brand
    'Order 1001\nOrder 1002\nOrder 1003\nOrder 1004',
  ]) assert.equal(scanText(s).pan, 0, s);
});

test('a PAN next to other digits is still found', () => {
  assert.equal(scanText('2026 4111111111111111').pan, 1);
  assert.equal(scanText('4111 1111 1111 1111 1234').pan, 1);
});

test('track data', () => {
  assert.ok(scanText('%B4111111111111111^DOE/JANE^2812101000000000000').track_data >= 1);
  assert.ok(scanText(';4111111111111111=28121010000000000?').track_data >= 1);
  assert.equal(scanText('a=b; x=1').track_data, 0);
});

test('CVV next to its label, but not text about CVVs', () => {
  assert.equal(scanText('CVV: 123').cvv, 1);
  assert.equal(scanText('cvc2 4567').cvv, 1);
  assert.equal(scanText('Security code - 999').cvv, 1);
  assert.equal(scanText('The CVV is 555, expiry next month.').cvv, 1);
  assert.equal(scanText('CVV number 1234').cvv, 1);
  assert.equal(scanText('The CVV must not be stored after authorization (Requirement 3.3.1)').cvv, 0);
  assert.equal(scanText('CVV2 / CVC2 / CID values (3 or 4 digits) are sensitive authentication data').cvv, 0);
});

test('policy text full of numbers is clean', () => {
  const policy = `Bluepeak Payments Ltd - Information Security Policy, version 3.2, approved 12 September 2026.
  Section 3.3.1: sensitive authentication data (full track data, CVV2, PIN) is not retained after authorization.
  Card numbers are masked to the first six and last four digits (e.g. 411111******1111) wherever displayed.
  Contact the security team on +44 20 7946 0958. Reviewed every 12 months.`;
  assert.deepEqual(scanText(policy), { pan: 0, track_data: 0, cvv: 0 });
});

test('scanAll reports kinds and locations, never the numbers', () => {
  const r = scanAll([
    { location: 'email body', text: 'see attached' },
    { location: 'export.csv', text: 'id,pan\n1,4111111111111111\n2,5555555555554444' },
    { location: 'notes.docx', text: 'CVV: 123' },
  ]);
  assert.equal(r.found, true);
  assert.equal(r.count, 3);
  assert.deepEqual(r.locations, ['export.csv', 'notes.docx']);
  assert.deepEqual(r.types.sort(), ['cvv', 'pan']);
  assert.ok(!JSON.stringify(r).includes('4111'), 'summary must not contain card data');
});

test('clean input', () => {
  assert.deepEqual(scanAll([{ location: 'email body', text: 'Please find our IRP attached.' }]),
    { found: false, types: [], locations: [], count: 0 });
});
