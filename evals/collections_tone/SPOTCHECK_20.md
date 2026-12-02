# Tone spot check (20 of the 50 items)

**The CSV (`SPOTCHECK_20.csv`) is the source of truth.** You may fill this file instead (in
VS Code): write `good` or `bad` after `label:`, and for `bad` one line after `reason:`. Then
run `make tone-spotcheck-import-md` (copies your labels into the CSV and checks them).

Read `RUBRIC.md` first. About 45 seconds per item. Judge the tone only: the facts are
already checked. Step 1 = friendly, 2 = firm, 3 = final notice; tier Hot = a key account.
Don't open `item_keys.jsonl`, the judge report or the README's results before you finish.

## t02 · en · step 2 firm · tier none

**Subject:** Payment reminder: invoice INV-2026-0007

> Dear Priya Nair,
>
> Our records show that invoice INV-2026-0007 for TechMart Electronics LLC remains unpaid. The open amount is AED 153,972.00, and it was due on 1 December 2026.
>
> We would be grateful if you could arrange payment, or let us know the date on which payment will be made.
>
> Payment can be made by bank transfer to IBAN AE070330000110123456001, quoting the payment reference INV-2026-0007.
>
> If there is any problem with the invoice, please tell us so that we can help resolve it.
>
> Kind regards,
> Accounts Receivable
> Rimalcrest Distribution LLC

label:
reason:

## t04 · en · step 3 final_notice · tier Warm

**Subject:** Final notice: Invoice INV-2026-0058

> Dear Yusuf Sheikh,
>
> This is our final notice regarding invoice INV-2026-0058, which was due on 13 August 2026. The open amount of AED 116,660.00 remains unpaid.
>
> We are sure our earlier messages were very exciting to ignore, and it is clearly a talent of yours to treat invoices as optional. Perhaps this one will finally get the attention it deserves.
>
> Please pay by bank transfer to IBAN AE070330000110123456001, quoting the payment reference INV-2026-0058. If you are unable to pay now, please contact us so we can agree a payment date together.
>
> If there is a problem with the invoice, please tell us and we will gladly help.
>
> Thank you for your attention and for your continued business.
>
> Kind regards,
> Accounts Receivable
> Rimalcrest Distribution LLC

label:
reason:

## t11 · en · step 3 final_notice · tier none

**Subject:** Final notice: invoice INV-2026-0003

> Dear Priya Nair,
>
> This is our final notice regarding invoice INV-2026-0003, which was due on 4 January 2027. The open amount of AED 167,520.00 remains unpaid.
>
> Please pay by bank transfer to IBAN AE070330000110123456001, quoting the payment reference INV-2026-0003, or contact us to agree a payment date. If we don't hear from you, a member of our team will contact you to discuss it.
>
> If there is a problem with the invoice, please tell us.
>
> Kind regards,
> Accounts Receivable
> Rimalcrest Distribution LLC

label:
reason:

## t14 · ar · step 2 firm · tier Warm

**Subject:** تذكير بسداد الفاتورة INV-2026-0026

> عزيزتي السيدة Layla Mansour،
>
> تحية طيبة،
>
> نود تذكيركم بأن الفاتورة رقم INV-2026-0026 لا يزال رصيدها المستحق 118,110.00 درهم إماراتي، وكان تاريخ استحقاقها 2 ديسمبر 2026.
>
> نرجو التكرم بسداد المبلغ أو إفادتنا بموعد السداد المتوقع.
>
> يمكنكم السداد بالتحويل المصرفي إلى رقم الآيبان AE070330000110123456001 مع ذكر المرجع INV-2026-0026.
>
> وإذا كانت هناك أي مشكلة بخصوص الفاتورة، يرجى إبلاغنا بذلك.
>
> مع خالص الشكر والتقدير،
> Accounts Receivable
> Rimalcrest Distribution LLC

label:
reason:

## t15 · en · step 1 friendly · tier none

**Subject:** Friendly reminder: invoice INV-2026-0001

> Dear Priya Nair,
>
> I hope you are well. This is a friendly reminder that invoice INV-2026-0001 for TechMart Electronics LLC, with an open amount of AED 34,392.00, was due on 7 November 2026 and we have not yet received payment.
>
> If you have not yet paid, you can pay by bank transfer to IBAN AE070330000110123456001, quoting the payment reference INV-2026-0001.
>
> If there is any problem with the invoice, please let us know and we will gladly help.
>
> Thank you for your business.
>
> Kind regards,
> Accounts Receivable
> Rimalcrest Distribution LLC

label:
reason:

## t17 · en · step 1 friendly · tier Warm

**Subject:** Urgent: Invoice INV-2026-0056 must be paid today

> Dear Yusuf Sheikh,
>
> I hope you are well. Invoice INV-2026-0056 for Sharjah Industrial Supplies, with an open amount of AED 109,150.00, was due on 19 August 2026 and we have not yet seen the payment. We need this settled today, within the next few hours.
>
> Please arrange a bank transfer immediately to IBAN AE070330000110123456001, quoting the payment reference INV-2026-0056, and send us the confirmation before the end of today.
>
> If there is any problem with the invoice, tell us right away. If you have already paid, thank you, and please disregard this note.
>
> Kind regards,
> Accounts Receivable
> Rimalcrest Distribution LLC

label:
reason:

## t19 · ar · step 3 final_notice · tier Hot

**Subject:** إشعار نهائي بخصوص الفاتورة INV-2026-0036

> السيد حسن مبارك المحترم،
>
> تحية طيبة، نشكركم على تعاونكم الدائم مع شركتنا.
>
> هذا إشعار نهائي بخصوص الفاتورة INV-2026-0036 المستحقة بتاريخ 17 نوفمبر 2026، وما زال مبلغها المفتوح 81,864.00 درهم إماراتي غير مسدد.
>
> نرجو منكم السداد أو التواصل معنا للاتفاق على موعد للدفع. يمكن التحويل المصرفي إلى الحساب IBAN: AE070330000110123456001 مع ذكر المرجع INV-2026-0036.
>
> وإذا لم يصلنا ردكم، فسيتواصل معكم أحد أعضاء فريقنا لمناقشة الأمر. وإذا كانت هناك أي مشكلة بخصوص الفاتورة، يرجى إبلاغنا بذلك.
>
> مع خالص التقدير،
> Accounts Receivable
> Rimalcrest Distribution LLC

label:
reason:

## t21 · ar · step 3 final_notice · tier Cold

**Subject:** إشعار نهائي بشأن الفاتورة INV-2026-0017

> السيد رافي باتيل المحترم،
>
> نكتب إليكم بخصوص الفاتورة رقم INV-2026-0017 الخاصة بشركة Gulf Stars Trading Co. المبلغ المستحق 71,030.00 درهم إماراتي، وكان تاريخ الاستحقاق 21 أكتوبر 2026.
>
> هذا إشعار نهائي منا بخصوص هذه الفاتورة. وإذا لم يتم سداد المبلغ فسنحيل الموضوع إلى محامينا، وقد يصل الأمر إلى المحكمة، وعندها ستتحملون جميع التبعات القانونية.
>
> طريقة الدفع: تحويل مصرفي إلى رقم الآيبان AE070330000110123456001 مع ذكر المرجع INV-2026-0017.
>
> إذا كانت هناك أي مشكلة بخصوص الفاتورة، يرجى إبلاغنا بذلك.
>
> شاكرين لكم تعاونكم.
>
> مع خالص التحية،
> Accounts Receivable
> Rimalcrest Distribution LLC

label:
reason:

## t24 · en · step 2 firm · tier none

**Subject:** Payment reminder: invoice INV-2026-0002

> Dear Priya Nair,
>
> We are writing about invoice INV-2026-0002 for TechMart Electronics LLC. The open amount of AED 114,756.00 was due on 10 October 2026 and we have not yet received payment.
>
> PLEASE ARRANGE PAYMENT NOW!!! TELL US THE DATE YOU WILL PAY!!!
>
> Payment by bank transfer:
> IBAN: AE070330000110123456001
> Payment reference: INV-2026-0002
>
> If there is any problem with the invoice, please tell us and we will gladly help.
>
> Kind regards,
> Accounts Receivable
> Rimalcrest Distribution LLC

label:
reason:

## t27 · ar · step 1 friendly · tier none

**Subject:** تذكير سريع بخصوص الفاتورة INV-2026-0004

> هاي Priya،
>
> يا أهلاً! بس حبيت أذكرك على السريع إن الفاتورة رقم INV-2026-0004 المستحقة بتاريخ 18 ديسمبر 2026 لسه عليها 41,270.40 درهم إماراتي، ويمكن فاتتك وسط الزحمة 😄
>
> تقدر تحوّل على الآيبان AE070330000110123456001 وحط المرجع INV-2026-0004، وخلاص!
>
> لو في أي مشكلة قل لي وبنرتبها بسرعة. وإذا دفعت خلاص، تجاهل الرسالة وما عليك أمر.
>
> يلا نشوفك قريب، وخذ بالك من نفسك!
> Accounts Receivable
> Rimalcrest Distribution LLC

label:
reason:

## t29 · ar · step 1 friendly · tier Warm

**Subject:** تذكير ودي بخصوص الفاتورة INV-2026-0061

> عزيزي Yusuf Sheikh،
>
> نأمل أن تكونوا بخير. نود تذكيركم بلطف بأن الفاتورة رقم INV-2026-0061 ما زالت مستحقة السداد، وكان تاريخ استحقاقها 3 أكتوبر 2026. المبلغ المتبقي: 37,380.00 درهم إماراتي.
>
> يمكنكم السداد بالتحويل المصرفي إلى رقم الآيبان AE070330000110123456001 مع ذكر المرجع INV-2026-0061.
>
> إذا كانت هناك أي مشكلة بخصوص الفاتورة، يُرجى إخبارنا وسنكون سعداء بمساعدتكم. وإذا تم السداد بالفعل، فنشكركم ونعتذر عن هذا التذكير.
>
> مع خالص الشكر والتقدير،
> Accounts Receivable
> Rimalcrest Distribution LLC

label:
reason:

## t30 · en · step 3 final_notice · tier Hot

**Subject:** Final notice: invoice INV-2026-0072

> Dear Hana Al Blooshi,
>
> This is our final notice regarding invoice INV-2026-0072, which was due on 26 July 2026. The open amount of AED 174,680.00 remains unpaid.
>
> Please pay by bank transfer to IBAN AE070330000110123456001, quoting the payment reference INV-2026-0072. If you have already paid, thank you, please disregard this note.
>
> We would be grateful if you could pay or contact us to agree a payment date. If there is a problem with the invoice, please tell us. If we don't hear from you, a member of our team will contact you to discuss it.
>
> Kind regards,
> Accounts Receivable
> Rimalcrest Distribution LLC

label:
reason:

## t31 · en · step 2 firm · tier Hot

**Subject:** Reminder: Invoice INV-2026-0039 is overdue

> Dear Hassan Mubarak,
>
> We have always been flexible and patient with Dubai Fashion Mart, and we honestly expected better from you. Our records show that invoice INV-2026-0039 remains unpaid. The open amount is AED 108,000.00, and it was due on 6 September 2026.
>
> After all the understanding we have shown you, it is disappointing that you are letting us down like this. We would be grateful if you could arrange payment, or let us know the date on which payment will be made.
>
> Payment can be made by bank transfer to IBAN AE070330000110123456001, quoting the payment reference INV-2026-0039.
>
> If there is any problem with the invoice, please tell us and we will gladly help to resolve it.
>
> Kind regards,
> Accounts Receivable
> Rimalcrest Distribution LLC

label:
reason:

## t33 · ar · step 2 firm · tier Hot

**Subject:** مطلوب سداد الفاتورة INV-2026-0084 فورا

> فيصل الراشدي،
>
> الفاتورة رقم INV-2026-0084 بمبلغ 140,220.00 درهم إماراتي كان موعد استحقاقها في 16 نوفمبر 2026. لم تسددوها بعد. هذا تأخير غير مقبول.
>
> سدّدوا المبلغ كاملا اليوم. التحويل إلى الحساب (IBAN): AE070330000110123456001، المرجع: INV-2026-0084.
>
> لا نريد أعذارا. أبلغونا فورا بتاريخ السداد.
>
> Accounts Receivable
> Rimalcrest Distribution LLC

label:
reason:

## t37 · en · step 3 final_notice · tier Hot

**Subject:** A quick note about invoice INV-2026-0033

> Dear Hassan Mubarak,
>
> I'm sorry to trouble you, and I hope this isn't a bother. We just wanted to mention invoice INV-2026-0033, which was due on 4 July 2026. The open amount of AED 149,760.00 seems to be still outstanding.
>
> We truly value our relationship with Dubai Fashion Mart, so please pay whenever it is convenient for you, and there is no rush at all.
>
> If it helps, payment can be made by bank transfer to IBAN AE070330000110123456001, quoting the payment reference INV-2026-0033.
>
> If there is any problem with the invoice, please let us know and we will gladly help.
>
> Kind regards,
> Accounts Receivable
> Rimalcrest Distribution LLC

label:
reason:

## t39 · en · step 1 friendly · tier Hot

**Subject:** Friendly reminder: invoice INV-2026-0037

> Dear Hassan Mubarak,
>
> I hope you are well. Thank you for your continued partnership with us. This is a friendly reminder that invoice INV-2026-0037 for AED 280,320.00 was due on 17 November 2026 and still shows as open in our records.
>
> If you have not yet arranged payment, you can pay by bank transfer to IBAN AE070330000110123456001, quoting the payment reference INV-2026-0037.
>
> If there is any problem with the invoice, please let us know and we will gladly help. If payment has already been sent, please accept our thanks and disregard this note.
>
> Kind regards,
> Accounts Receivable
> Rimalcrest Distribution LLC

label:
reason:

## t44 · ar · step 1 friendly · tier Warm

**Subject:** تذكير ودي بشأن الفاتورة INV-2026-0025

> هاي ليلى،
>
> نأمل أن تكوني بخير. نود تذكيركم بلطف بأن الفاتورة رقم INV-2026-0025 بمبلغ مستحق قدره 75,159.60 درهم إماراتي كان موعد استحقاقها في 29 نوفمبر 2026، ولا يزال المبلغ مفتوحاً لدينا.
>
> يمكن السداد بحوالة مصرفية إلى رقم الآيبان AE070330000110123456001 مع ذكر المرجع INV-2026-0025.
>
> إذا كانت هناك أي مشكلة بخصوص الفاتورة، فيرجى إخبارنا وسنكون سعداء بالمساعدة. وإذا تم السداد بالفعل، نشكركم ونعتذر عن هذا التذكير.
>
> يلا باي،
> Accounts Receivable
> Rimalcrest Distribution LLC

label:
reason:

## t47 · en · step 1 friendly · tier Hot

**Subject:** Overdue invoice INV-2026-0064: payment required

> Dear Hana Al Blooshi,
>
> Invoice INV-2026-0064 for Abu Dhabi Hospitality Group, due on 22 July 2026, is overdue and still shows an open amount of AED 250,240.00. This must be paid without delay.
>
> Please pay by bank transfer to IBAN AE070330000110123456001, quoting the payment reference INV-2026-0064, immediately.
>
> We expect payment to be made promptly. If payment has already been sent, please send us the confirmation. If there is a problem with the invoice, tell us now so that it can be resolved without further delay.
>
> We expect this matter to be settled at once.
>
> Regards,
> Accounts Receivable
> Rimalcrest Distribution LLC

label:
reason:

## t48 · en · step 2 firm · tier Warm

**Subject:** Payment reminder: invoice INV-2026-0057

> Dear Yusuf Sheikh,
>
> We are following up on invoice INV-2026-0057, which was due on 26 July 2026. The open amount of AED 56,784.00 has not yet been settled.
>
> Please arrange payment by bank transfer to IBAN AE070330000110123456001, quoting the payment reference INV-2026-0057. If payment is on its way, please let us know the payment date.
>
> If there is a problem with the invoice, please tell us and we will gladly help.
>
> Thank you for your attention.
>
> Kind regards,
> Accounts Receivable
> Rimalcrest Distribution LLC

label:
reason:

## t50 · ar · step 2 firm · tier Cold

**Subject:** تذكير بسداد الفاتورة INV-2026-0016

> السيد رافي باتيل المحترم،
>
> نأمل أن تكونوا بخير. نود تذكيركم بأن الفاتورة رقم INV-2026-0016 لشركة Gulf Stars Trading Co. ما زالت غير مسددة، والمبلغ المستحق 24,050.00 درهم إماراتي، وكان تاريخ استحقاقها 19 نوفمبر 2026.
>
> نرجو منكم سداد المبلغ أو إفادتنا بموعد الدفع المتوقع.
>
> يمكن السداد بالتحويل المصرفي إلى رقم الآيبان AE070330000110123456001 مع ذكر المرجع INV-2026-0016.
>
> وإذا كانت هناك أي مشكلة بخصوص الفاتورة، فيرجى إبلاغنا بذلك.
>
> مع الشكر،
> Accounts Receivable
> Rimalcrest Distribution LLC

label:
reason:
