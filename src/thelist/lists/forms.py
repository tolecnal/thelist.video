from django import forms

from thelist.lists.models import MovieList


class ListForm(forms.ModelForm):  # type: ignore[type-arg]
    visibility = forms.ChoiceField(choices=MovieList.Visibility.choices, widget=forms.RadioSelect)
    accent = forms.ChoiceField(
        choices=MovieList.Accent.choices,
        widget=forms.RadioSelect,
        required=False,
        initial=MovieList.Accent.ROSE,
    )

    class Meta:
        model = MovieList
        fields = ("title", "description", "visibility", "accent")

    def clean_accent(self) -> str:
        val = self.cleaned_data.get("accent") or MovieList.Accent.ROSE
        valid = {c[0] for c in MovieList.Accent.choices}
        return val if val in valid else MovieList.Accent.ROSE


class NoteForm(forms.Form):
    note = forms.CharField(max_length=500, required=False)
