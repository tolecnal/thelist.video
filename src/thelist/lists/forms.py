from django import forms

from thelist.lists.models import MovieList


class ListForm(forms.ModelForm):  # type: ignore[type-arg]
    visibility = forms.ChoiceField(choices=MovieList.Visibility.choices, widget=forms.RadioSelect)

    class Meta:
        model = MovieList
        fields = ("title", "description", "visibility")


class NoteForm(forms.Form):
    note = forms.CharField(max_length=500, required=False)
