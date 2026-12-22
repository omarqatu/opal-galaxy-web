"""Contact settings: every public contact detail moves into one setting, with a weekly schedule.

«أرقام التواصل» becomes «إعدادات التواصل · Contact settings» and gains the email, the office
address, a Google Maps link, the editorial working-hours summary, bilingual notes and a structured
weekly schedule (WorkingHours, one row per weekday).

Schema only: this migration adds, it removes nothing and it reads no data. The values are copied
across in 0018 and the old columns are dropped in 0019, so an upgrade can be stopped between the
three with the site still serving. The model keeps its class name, and so keeps the permission
`core.change_contactnumbers` that the Admin group was granted in 0015, and its admin address.
"""
from django.db import migrations, models
import django.db.models.deletion
import django.core.validators
import modelcluster.fields


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0016_lead"),
    ]

    operations = [
        migrations.AlterModelOptions(
            name="contactnumbers",
            options={
                "verbose_name": "إعدادات التواصل · Contact settings",
                "verbose_name_plural": "إعدادات التواصل · Contact settings",
            },
        ),
        migrations.AddField(
            model_name="contactnumbers",
            name="address_ar",
            field=models.CharField(
                blank=True,
                help_text="يُترك فارغاً إلى أن يُكتب العنوان بالعربية؛ عندها يظهر العنوان الإنجليزي.",
                max_length=200,
                verbose_name="العنوان (AR)",
            ),
        ),
        migrations.AddField(
            model_name="contactnumbers",
            name="address_en",
            field=models.CharField(
                blank=True, max_length=200, verbose_name="العنوان (EN)"
            ),
        ),
        migrations.AddField(
            model_name="contactnumbers",
            name="email",
            field=models.EmailField(
                blank=True, max_length=254, verbose_name="البريد الإلكتروني · Email"
            ),
        ),
        migrations.AddField(
            model_name="contactnumbers",
            name="google_maps_url",
            field=models.URLField(
                blank=True,
                help_text="عند تعبئته يصبح العنوان رابطاً. اتركه فارغاً ليظهر العنوان نصاً.",
                verbose_name="رابط خرائط جوجل · Google Maps",
            ),
        ),
        migrations.AddField(
            model_name="contactnumbers",
            name="hours_short_ar",
            field=models.CharField(
                blank=True, max_length=120, verbose_name="ملخص أوقات العمل (AR)"
            ),
        ),
        migrations.AddField(
            model_name="contactnumbers",
            name="hours_short_en",
            field=models.CharField(
                blank=True,
                help_text="سطر واحد مختصر، مثل: Saturday – Thursday 8:00 – 18:00",
                max_length=120,
                verbose_name="ملخص أوقات العمل (EN)",
            ),
        ),
        migrations.AddField(
            model_name="contactnumbers",
            name="mark_summary_reviewed",
            field=models.BooleanField(
                default=False,
                help_text="ضع العلامة واحفظ لتأكيد أن الملخص ما زال صحيحاً بعد تعديل الجدول الأسبوعي، دون تغيير نصه. تُزال العلامة تلقائياً بعد الحفظ.",
                verbose_name="تمت مراجعة الملخص · Mark as reviewed",
            ),
        ),
        migrations.AddField(
            model_name="contactnumbers",
            name="schedule_changed_at",
            field=models.DateTimeField(blank=True, editable=False, null=True),
        ),
        migrations.AddField(
            model_name="contactnumbers",
            name="summary_reviewed_at",
            field=models.DateTimeField(blank=True, editable=False, null=True),
        ),
        migrations.AddField(
            model_name="contactnumbers",
            name="working_hours_note_ar",
            field=models.TextField(blank=True, verbose_name="ملاحظات وعطلات (AR)"),
        ),
        migrations.AddField(
            model_name="contactnumbers",
            name="working_hours_note_en",
            field=models.TextField(
                blank=True,
                help_text="اختياري، مثل العطل الرسمية أو دوام رمضان.",
                verbose_name="ملاحظات وعطلات (EN)",
            ),
        ),
        migrations.AlterField(
            model_name="contactnumbers",
            name="call_number",
            field=models.CharField(
                blank=True,
                help_text="مثال: 971541981593",
                max_length=15,
                validators=[
                    django.core.validators.RegexValidator(
                        "^[1-9]\\d{7,14}$",
                        "اكتب الرقم بالصيغة الدولية بأرقام فقط، دون علامة + ودون صفر أو مسافات: رمز الدولة ثم الرقم، مثل 971541981593 للجوال أو 97143551234 للهاتف الأرضي. (Digits only, international format without +: country code then the number, e.g. 971541981593 or 97143551234.)",
                    )
                ],
                verbose_name="رقم الاتصال · Telephone",
            ),
        ),
        migrations.AlterField(
            model_name="contactnumbers",
            name="whatsapp_number",
            field=models.CharField(
                blank=True,
                help_text="مثال: 971541981593",
                max_length=15,
                validators=[
                    django.core.validators.RegexValidator(
                        "^[1-9]\\d{7,14}$",
                        "اكتب الرقم بالصيغة الدولية بأرقام فقط، دون علامة + ودون صفر أو مسافات: رمز الدولة ثم الرقم، مثل 971541981593 للجوال أو 97143551234 للهاتف الأرضي. (Digits only, international format without +: country code then the number, e.g. 971541981593 or 97143551234.)",
                    )
                ],
                verbose_name="رقم الواتساب · WhatsApp",
            ),
        ),
        migrations.CreateModel(
            name="WorkingHours",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                (
                    "sort_order",
                    models.IntegerField(blank=True, editable=False, null=True),
                ),
                (
                    "weekday",
                    models.PositiveSmallIntegerField(
                        choices=[
                            (0, "Saturday"),
                            (1, "Sunday"),
                            (2, "Monday"),
                            (3, "Tuesday"),
                            (4, "Wednesday"),
                            (5, "Thursday"),
                            (6, "Friday"),
                        ],
                        verbose_name="اليوم · Day",
                    ),
                ),
                (
                    "is_closed",
                    models.BooleanField(default=False, verbose_name="مغلق · Closed"),
                ),
                (
                    "opens_at",
                    models.TimeField(blank=True, null=True, verbose_name="من · Opens"),
                ),
                (
                    "closes_at",
                    models.TimeField(
                        blank=True, null=True, verbose_name="إلى · Closes"
                    ),
                ),
                (
                    "opens_at_2",
                    models.TimeField(
                        blank=True,
                        null=True,
                        verbose_name="فترة ثانية: من · Second shift opens",
                    ),
                ),
                (
                    "closes_at_2",
                    models.TimeField(
                        blank=True,
                        null=True,
                        verbose_name="فترة ثانية: إلى · Second shift closes",
                    ),
                ),
                (
                    "settings",
                    modelcluster.fields.ParentalKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="working_hours",
                        to="core.contactnumbers",
                    ),
                ),
            ],
            options={
                "verbose_name": "يوم عمل · Working day",
                "verbose_name_plural": "أيام العمل · Working days",
                "ordering": ["weekday"],
                "constraints": [
                    models.UniqueConstraint(
                        fields=("settings", "weekday"),
                        name="core_workinghours_one_per_weekday",
                    )
                ],
            },
        ),
    ]
